/*
 * ROAD SCOUT RADAR - Arduino Nano ESP32 - full lean detector
 * ---------------------------------------------------------------------------
 * Drives the salvaged Cobra Road Scout MAX2870 front end and detects X/K/Ka
 * radar + laser on RSSI + LASER burst capture (the path proven on the GIGA
 * bench; AF/FFT dropped by design). Port of giga-radar's detection to ESP32-S3.
 *
 * Per frame: pick a band slot -> (tune MAX2870 + wait LOCK, or stay parked) ->
 * burst-sample RSSI & LASER at 2.5 kHz for ~100 ms -> compare the peak to that
 * slot's learned baseline -> alert (+ band vote) -> emit a JSON frame on USB
 * serial, and over WiFi UDP if configured. Band table/WiFi persist in NVS.
 *
 * Wiring (lean): EN->D2 RF->D5 CLK->D13 MOSI->D11 LE->D10 LD->D3,
 *   RSSI->A0 (10k/18k), LASER->A3 (10k/18k); AF->A1 & VTUNE->A2 read for
 *   telemetry only. Module 5 V external, common GND.
 *
 * Serial @115200 (and UDP). Commands:
 *   r/p EN   i init   f <MHz> tune   park <MHz>   sweep <a> <b> <st>
 *   sf <slot> <MHz> <name>   s <slot> <hex> <bits> <name>   band auto|<n>|list
 *   del <slot>   cal   sens <dB-ish>   sim rssi <v>|laser <v>|off
 *   wifi <ssid> <pass>   udp <ip> <port>   wifi on|off   net
 *   mon (toggle human line)   json (toggle JSON frames)   save | load | wipe | help
 */
#include <Arduino.h>
#include <WiFi.h>
#include <WiFiUdp.h>
#include <Preferences.h>
#include <BLEDevice.h>
#include <BLEServer.h>
#include <BLEUtils.h>
#include <BLE2902.h>
#include "driver/adc.h"   // adc1_get_raw: the fast path for the laser timing capture (core 2.0.x has no continuous-ADC API)

struct Burst { float mean, mx; int pulses; };   // early: Arduino hoists function prototypes above the first definition

// ---------------- pins ----------------
#define PIN_EN 2
#define PIN_LD 3
#define PIN_RF 5
#define PIN_LE 10
#define PIN_DATA 11
#define PIN_CLK 13
#define PIN_RSSI A0
#define PIN_AF   A1
#define PIN_VTUNE A2
#define PIN_LASER A3

static const float VFS = 3.3f;                 // ADC full-scale (11 dB)
static const float DIV = (10.0f + 18.0f) / 18.0f;
static const float VTR = (100.0f + 47.0f) / 47.0f;
static inline float rawV(int raw, float ratio){ return raw * (VFS / 4095.0f) * ratio; }
static float readVcal(int pin, float ratio){ uint32_t a=0; for(int i=0;i<8;i++) a+=analogReadMilliVolts(pin); return (a/8.0f)/1000.0f*ratio; }

// ---------------- PLL bus + MAX2870 (bench-proven, from giga-radar) ----------------
static const uint32_t HALF_BIT_US = 50, LOCK_TIMEOUT_MS = 50, PLL_SETTLE_MS = 10;
struct PllBus {
  bool dataOnRising=true, leActiveHigh=true, invertData=false; uint32_t halfBitUs=HALF_BIT_US;
  void begin(){ pinMode(PIN_LE,OUTPUT); pinMode(PIN_DATA,OUTPUT); pinMode(PIN_CLK,OUTPUT); pinMode(PIN_LD,INPUT); idle(); }
  void idle(){ digitalWrite(PIN_CLK,dataOnRising?LOW:HIGH); digitalWrite(PIN_LE,leActiveHigh?LOW:HIGH); digitalWrite(PIN_DATA,invertData?HIGH:LOW); }
  bool locked() const { return digitalRead(PIN_LD)==HIGH; }
  void sendWord(uint32_t v,uint8_t bits){ idle(); delayMicroseconds(halfBitUs);
    for(int i=bits-1;i>=0;i--){ int b=(v>>i)&1; digitalWrite(PIN_DATA,invertData?!b:b); delayMicroseconds(halfBitUs);
      digitalWrite(PIN_CLK,dataOnRising?HIGH:LOW); delayMicroseconds(halfBitUs); digitalWrite(PIN_CLK,dataOnRising?LOW:HIGH); }
    delayMicroseconds(halfBitUs); digitalWrite(PIN_LE,leActiveHigh?HIGH:LOW); delayMicroseconds(halfBitUs*2);
    digitalWrite(PIN_LE,leActiveHigh?LOW:HIGH); delayMicroseconds(halfBitUs); digitalWrite(PIN_DATA,invertData?HIGH:LOW); }
  int sendAndWait(uint32_t v,uint8_t bits){ bool before=locked(); sendWord(v,bits); uint32_t t0=millis(); bool low=!before;
    while(millis()-t0<LOCK_TIMEOUT_MS){ bool ld=locked(); if(!ld)low=true; if(ld&&low) return (int)(millis()-t0);} return -1; }
} bus;

struct Max2870 {
  double refHz=25e6; uint8_t cp=7,mux=6,ldMode=1,pdp=1; bool outA=true,outB=true; uint32_t regs[6]={0,1,2,3,4,5};
  double factual=0; uint16_t N=0; uint8_t diva=0; bool intN=false; const char* err="";
  static constexpr double VCO_MIN=3.0e9,VCO_MAX=6.0e9,FOUT_MIN=23.5e6; static constexpr uint16_t MOD=4095; static constexpr double PFD_MAX_FRAC=50e6;
  bool tune(double fout,bool fi){ err=""; if(fout<FOUT_MIN||fout>VCO_MAX){err="range";return false;}
    double fv=fout; uint8_t dv=0; while(fv<VCO_MIN&&dv<7){fv*=2;dv++;} if(fv<VCO_MIN){err="div";return false;}
    uint8_t D=0,T=0; uint16_t R=1; double fp=refHz; if(fp>PFD_MAX_FRAC){T=1;fp=refHz/2;}
    double ratio=fv/fp; uint32_t n=(uint32_t)ratio,fr=(uint32_t)lround((ratio-n)*MOD); if(fr>=MOD){n++;fr=0;} if(fi){if(fr>MOD/2)n++;fr=0;}
    bool isInt=(fr==0); if(isInt&&(n<16||n>65535)){err="N";return false;} if(!isInt&&(n<19||n>4091)){err="N";return false;}
    factual=(fp*(n+fr/(double)MOD))/(double)(1u<<dv); N=n; diva=dv; intN=isInt;
    uint16_t BS=(uint16_t)ceil(fp/50e3); if(BS<1)BS=1; if(BS>1023)BS=1023; uint32_t CD=(uint32_t)ceil(400e-6*fp/MOD); if(CD<1)CD=1; if(CD>4095)CD=4095;
    regs[0]=((isInt?1u:0u)<<31)|((uint32_t)n<<15)|((uint32_t)fr<<3);
    regs[1]=((isInt?1u:0u)<<31)|((isInt?0u:1u)<<29)|(1u<<15)|((uint32_t)MOD<<3)|1u;
    regs[2]=((fp<=32e6?0u:1u)<<31)|((uint32_t)mux<<26)|((uint32_t)D<<25)|((uint32_t)T<<24)|((uint32_t)R<<14)|(1u<<13)|((uint32_t)cp<<9)|((isInt?1u:0u)<<8)|((uint32_t)(pdp&1)<<6)|2u;
    regs[3]=(1u<<24)|((uint32_t)CD<<3)|3u;
    regs[4]=(0x18u<<26)|((uint32_t)(BS>>8)<<24)|(1u<<23)|((uint32_t)dv<<20)|((uint32_t)(BS&0xFF)<<12)|((outB?1u:0u)<<8)|(3u<<6)|((outA?1u:0u)<<5)|(3u<<3)|4u;
    regs[5]=(1u<<24)|((uint32_t)(ldMode&3)<<22)|5u; return true; }
  void writeAll(){ for(int i=5;i>=0;i--) bus.sendWord(regs[i],32); }
  void init(){ writeAll(); delay(20); writeAll(); }
} pll;

// ---------------- band table ----------------
struct Band { char name[8]; double freqMHz; uint32_t rawWord; uint8_t bits; float base; float dev; int persist; float voteV; };
static const int MAX_BANDS=8;
Band bands[MAX_BANDS]; int nBands=0;
int curBand=0; bool sweepAuto=true;
double parkMHz=4000.0;                 // where the LO sits when a slot has no real freq

// ---------------- detection state ----------------
float marginV=0.10f;                   // threshold FLOOR (volts) - never alert below this
float kSigma=6.0f;                      // CFAR: alert threshold = max(marginV, kSigma * per-band noise deviation)
int   learnFrames=0;                    // >0 while (re)learning the floor; autosaves tuning to NVS when it hits 0
const int RSSI_PERSIST=2, LASER_PERSIST=2, ALERT_END_FRAMES=3;
// LASER (2026-10-15, "laser2"): a lidar gun is a train of short IR pulses; sunlight and room light are a steady level. The decision
// is the PULSE content of one sample window - the peak over the window's own mean, and how many samples sit above it - never the
// level against a remembered baseline (the old rule: base 0.12 V, diode at 2 V in daylight -> "hit" on the first frame, and the
// baseline was only allowed to learn while NOT hit, so it stayed latched at 100 % for as long as there was light).
float laserBase=0.12f; int laserPersist=0;      // laserBase = ambient level, always tracked; reported, not the trigger
float LASER_JUMP=0.30f;                         // pulse excursion over the window mean that counts
const int LASER_MIN_PULSES=2;                   // samples above mean+LASER_JUMP in one window before it is a hit
const int LASER_BLIND_RAW=3700;                 // window mean this close to the ADC ceiling = the diode is saturated by ambient light
const float LASER_MAX_DUTY=0.25f;               // room light FLICKERS (100/120 Hz mains ripple: ~1.4 V, most samples above mean) - a lidar
                                                // gun's pulses fill only a small slice of the window, so a window mostly "above" is light, not laser
float laserAc=0, laserDuty=0; bool laserBlind=false; int laserN=0;
bool laserEn=false;   // OFF by default until the pulse rule is proven on the road (`laser on` / `laser off`, saved)
// LIDAR SOURCE (2026-10-18): a 905 nm SCANNER or another vehicle's lidar floods the diode nearly continuously - a strong
// excursion that is NOT the gun's short low-duty pulse train (a spinning RPLIDAR aimed at the lens reads exc 1-3 V, duty 0.6-0.9).
// Gated high (sunlight glint stays <0.1 V through the optics, so it never qualifies) and held several frames (a glint is brief).
// Separate enable + its own class so the gun alert stays clean and the drive data tells "gun" from "scanner" apart.
// v2 (2026-10-19, adaptive): a FIXED 0.80 V gate false-alerted in daylight (ambient excursion there averaged 0.82 V; in shade it is
// 0.02 V). The gate is now learned from the sensor's own surroundings, CFAR-style like the radar path: an excursion floor and its
// typical deviation, alert above max(LIDAR_MIN, floor + max(LIDAR_MARGIN, LIDAR_K * dev)). It learns fast while quiet and slowly
// during a hit, so a source that appears is not absorbed at once. All of it is tunable live (`lidar k|min|margin|learn`, saved).
float LIDAR_MIN=0.50f, LIDAR_MARGIN=0.30f, LIDAR_K=5.0f, LIDAR_LEARN=0.02f;   // LIDAR_LEARN per frame (~7 frames/s: ~7 s)
// The deviation learns FAST (always): a jump into sunlight inflates it within a couple of frames, so the gate rises over the new
// light before 4 frames persist - simulated on real shade data + this morning's daylight profile: 0 false alerts (slow learning
// gave ~1 s of alert on every shade->sun step). The trade-off, measured on the real C1 recording: a steady close-range FLOOD now
// reads like a step into sunlight and is absorbed too - this photodiode cannot tell the two apart; sharp intermittent pulses that
// stand out from the local light still alert. `lidar capture on` records what trips it, to find a real discriminator.
float LIDAR_DEV_LEARN=0.10f;
const float LIDAR_LEARN_HIT_DIV=5.0f;   // while hit, learn this many times slower (~35 s): a passing source stays visible
const int LIDAR_PERSIST=4;              // sustained over this many frames - a real source dwells, a passing glint does not
int lidarPersist=0; bool lidarEn=false; // OFF by default (other vehicles' lidar is increasingly common; opt in with `lidar on`)
float lidarFloor=-1, lidarDev=0.02f, lidarThr=0.50f;
// Raw laser window capture (to see WHAT tripped it - steady light, a PWM-flickering LED, a scanner): `laser raw` dumps the next
// window; `lidar capture on` dumps the window that STARTS each would-be lidar hit (works with lidar alerts off), at most every 5 s.
int laserRaw[160]; int laserRawN=0; bool laserRawWant=false, lidarCapture=false; uint32_t lidarCapAt=0;
bool  alertOn=false; uint32_t alertStart=0; char alertBand[8]="?"; char alertSrc[8]="-"; int clearRun=0; float alertPeak=0;
float simRssi=0, simLaser=0; bool simOn=false;

// ---------------- output / net ----------------
bool monOn=false, jsonOn=true;
Preferences prefs;
WiFiUDP udp; bool wifiWant=false, wifiUp=false; char ssid[33]="", pass[65]="", ssid2[33]="", pass2[65]=""; IPAddress udpIP(100,100,233,56); uint16_t udpPort=5005;
uint32_t wifiRetryAt=0;   // 2026-10-15: a second network (DeckNet, the deck's own WiFi) and reconnects, so the detector can live away from the deck

// ---------------- helpers ----------------
static void setEN(bool on){ digitalWrite(PIN_EN,on?HIGH:LOW); digitalWrite(PIN_RF,on?HIGH:LOW); }
static void tuneTo(double mhz){ if(!pll.tune(mhz*1e6,true)){ return; } pll.writeAll(); bus.sendAndWait(pll.regs[0],32); }

static Burst burst(int pin, int ms, float ratio, float pulseThr){
  uint32_t t0=micros(), period=400, next=t0; long sum=0; int n=0,mx=0,pul=0; int thr=(int)(pulseThr/( (VFS/4095.0f)*ratio ));
  while((micros()-t0) < (uint32_t)ms*1000){
    while((int32_t)(micros()-next)<0){} next+=period;
    int v=analogRead(pin); sum+=v; n++; if(v>mx)mx=v; if(v>thr)pul++;
  }
  Burst b; b.mean=rawV(n?sum/n:0,ratio); b.mx=rawV(mx,ratio); b.pulses=pul; return b;
}

// the laser window keeps its samples (30 ms at 2.5 kHz = 75) so the pulse count can be taken against the window's OWN mean
static Burst laserBurst(int pin,int ms,float ratio,float jump,int* rawMean){
  static int s[160]; uint32_t t0=micros(), period=400, next=t0; int n=0;
  while((micros()-t0) < (uint32_t)ms*1000 && n<160){ while((int32_t)(micros()-next)<0){} next+=period; s[n++]=analogRead(pin); }
  long sum=0; int mx=0; for(int i=0;i<n;i++){ sum+=s[i]; if(s[i]>mx)mx=s[i]; }
  int mean=n?(int)(sum/n):0; int thr=mean+(int)(jump/((VFS/4095.0f)*ratio)); int pul=0; for(int i=0;i<n;i++) if(s[i]>thr) pul++;
  memcpy(laserRaw,s,n*sizeof(int)); laserRawN=n;                   // kept for `laser raw` / `lidar capture`
  *rawMean=mean; laserN=n; Burst b; b.mean=rawV(mean,ratio); b.mx=rawV(mx,ratio); b.pulses=pul; return b;
}

static void emit(const char* band,bool lock,Burst&rs,Burst&ls,float af,float vt,bool alert,const char*src,const char*cls){
  if(jsonOn){
    char js[400];
    snprintf(js,sizeof js,
     "{\"t\":%lu,\"band\":\"%s\",\"lock\":%d,\"synth\":%.1f,\"rssi_v\":%.3f,\"rssi_max_v\":%.3f,\"rssi_pulses\":%d,"
     "\"laser_v\":%.3f,\"laser_max_v\":%.3f,\"laser_pulses\":%d,\"laser_duty\":%.2f,\"laser_blind\":%d,\"lidar_thr\":%.3f,\"af_v\":%.3f,\"vtune_v\":%.2f,\"alert\":%d,\"src\":\"%s\",\"class\":\"%s\"%s}",
     (unsigned long)millis(),band,lock?1:0,pll.factual/1e6,rs.mean,rs.mx,rs.pulses,ls.mean,ls.mx,ls.pulses,laserDuty,laserBlind?1:0,lidarThr,af,vt,alert?1:0,src,cls,simOn?",\"sim\":true":"");
    Serial.println(js);
    if(wifiUp){ udp.beginPacket(udpIP,udpPort); udp.print(js); udp.endPacket(); }
  }
  if(monOn){ Serial.printf("[%s] lock=%d rssi=%.3f(max %.3f,p%d) laser=%.3f alert=%d %s %s\n",band,lock,rs.mean,rs.mx,rs.pulses,ls.mean,alert?1:0,src,cls); }
}

bool bleConn=false; static void bleNotify(const char* s);   // BLE: defined below, used by doFrame

uint32_t frameCount=0, lastHb=0; char udpCmd[200]; uint32_t bootMs=0; static void handle(String c);
static void emitLine(const String& js){ Serial.println(js); if(wifiUp){ udp.beginPacket(udpIP,udpPort); udp.print(js); udp.endPacket(); } }
// one laser window as volts (30 ms at 2.5 kHz), with what the lidar rule saw - lands in the bridge's events log
static void laserRawDump(const char* why){
  String js="{\"event\":\"laser_raw\",\"why\":\""+String(why)+"\",\"n\":"+String(laserRawN)+",\"ac\":"+String(laserAc,3)+",\"duty\":"+String(laserDuty,2)+
            ",\"floor\":"+String(lidarFloor,3)+",\"dev\":"+String(lidarDev,3)+",\"thr\":"+String(lidarThr,3)+",\"v\":[";
  for(int i=0;i<laserRawN;i++){ js+=String(rawV(laserRaw[i],DIV),3); if(i+1<laserRawN) js+=","; }
  js+="]}"; emitLine(js);
}

// ---------------- LASER TIMING CAPTURE (2026-10-19) ----------------
// A lidar gun fires ~10-30 ns 905 nm pulses at a steady, model-specific rate (a few hundred a second); a scanning lidar fires fast
// bursts repeating at its spin rate (~10 Hz); sunlight, shade and tunnels have NO pulse train. The 2.5 kHz frame window cannot see
// that. This samples the laser line as fast as the ADC allows (adc1_get_raw), finds each flash (the line DROPS when lit), and reports
// the spacing - pulse rate, its steadiness, the burst pattern - and a verdict. It also shows whether the Road Scout front end stretches
// the nanosecond pulses enough for the ADC to see them at all (if not: a comparator into an interrupt pin is the next step).
//   laser fast [ms] [raw]    capture now (default 150 ms, up to 400); `raw` also sends the waveform (event laser_fast_raw chunks)
//   laser fast auto on|off   capture by itself when the laser line moves (frame excursion > trig), 400 ms capture, at most every 4 s
//   laser fast trig <V>      that trigger level (default 0.08 V)
static const int FAST_MAX=12000;                                      // 24 KB of samples; long captures are paced down to fit
static uint16_t fastBuf[FAST_MAX]; static uint32_t fastBlk[FAST_MAX/32+2];   // a micros() stamp every 32 samples: WiFi/BLE gaps show
bool fastAuto=false; float fastTrig=0.08f; uint32_t fastAt=0; int fastCh=-2;
// FRONT-END CONTROL (owner 2026-10-19, from the FCC internal photos of the iRAD-CAM_RD REV.C board): the RF board's connector also
// has SHIFT and PWM_BIAS, which the stock controller drives and this sketch never did. PWM_BIAS most likely sets the ST55 LNA /
// oscillator bias through the board's own filter; undriven, the front end may sit unbiased (only close sources heard, LO-independent).
// Both pins stay high-impedance (exactly as before) until asked:
//   bias <0-100>   PWM_BIAS duty in %, 20 kHz      bias off   back to high-impedance
//   shift 0|1      SHIFT low / high                 shift off  back to high-impedance
//   bias read      the BIAS test pad through a 160k/160k divider on D4 (a negative bias reads 0), plus the SDATA line
//   sdata          watch the SDATA pad on D8 (10k series, input only) for 300 ms: idle level and edge count
// Wiring: PWM_BIAS -> 1k -> D6, SHIFT -> 1k -> D7, BIAS -> 160k -> D4 (160k D4 to GND), SDATA -> 10k -> D8.
// D4 is the one free ADC1 pin (A4-A7 are ADC2, unreadable while WiFi runs). Never saved: every boot starts hi-Z.
#define PIN_PWM_BIAS 6
#define PIN_SHIFT    7
#define PIN_BIASRD   4
#define PIN_SDATA    8
int biasDuty=-1, shiftState=-1;                                       // -1 = high-impedance (not driven)
static void biasSet(int pct){
  if(pct<0){ ledcDetachPin(PIN_PWM_BIAS); pinMode(PIN_PWM_BIAS,INPUT); biasDuty=-1; return; }
  pct=constrain(pct,0,100); ledcSetup(4,20000,10); ledcAttachPin(PIN_PWM_BIAS,4); ledcWrite(4,(uint32_t)pct*1023/100); biasDuty=pct; }
static void shiftSet(int v){ if(v<0){ pinMode(PIN_SHIFT,INPUT); shiftState=-1; return; } pinMode(PIN_SHIFT,OUTPUT); digitalWrite(PIN_SHIFT,v?HIGH:LOW); shiftState=v?1:0; }
static const float BIAS_DIV = 2.0f;                                   // 160k series + 160k to GND on D4 (owner's parts, 2026-10-20)
static float biasReadV(){ long a=0; for(int i=0;i<32;i++) a+=analogRead(PIN_BIASRD); return rawV(a/32,BIAS_DIV); }
static String sdataWatch(int ms){ pinMode(PIN_SDATA,INPUT); int lvl0=digitalRead(PIN_SDATA), last=lvl0, edges=0, highs=0, n=0; uint32_t t0=millis();
  while(millis()-t0<(uint32_t)ms){ int v=digitalRead(PIN_SDATA); if(v!=last){ edges++; last=v; } highs+=v; n++; }
  return "\"sdata_idle\":"+String(lvl0)+",\"sdata_edges\":"+String(edges)+",\"sdata_high_pct\":"+String(n?100.0f*highs/n:0,1); }


// PIN TEST (owner 2026-10-20): `pintest` reads every line wired to the Nano at idle, then works each control line in turn and records
// what the inputs do. One JSON event per step (event "pintest"). About 8 s; the radar loop pauses meanwhile and is restored after.
//   idle   all inputs + the PWM_BIAS / SHIFT pads read through their 1k (D6/D7 are ADC1 pins; >= 3.2 V = pulled to 5 V, not driven)
//   en / rf    EN and RF low then high (separately)            tune   3000 / 4000 / 5000 / 6000 / 1100 MHz: lock and VTUNE
//   shift  0, 1, released      bias  0 / 25 / 50 / 75 / 100 %, released (skipped if its pad sits at 5 V)
static float avgV(int pin,float ratio){ long a=0; for(int i=0;i<24;i++) a+=analogRead(pin); return rawV(a/24,ratio); }
static String snap(){
  return "\"rssi\":"+String(avgV(PIN_RSSI,DIV),3)+",\"af\":"+String(avgV(PIN_AF,DIV),3)+",\"vtune\":"+String(avgV(PIN_VTUNE,DIV),3)+
    ",\"laser\":"+String(avgV(PIN_LASER,DIV),3)+",\"ld\":"+String(digitalRead(PIN_LD))+",\"lock\":"+String(bus.locked()?1:0)+",\"bias_v\":"+String(biasReadV(),3); }
static void ptEmit(const char* step,const String& extra){ emitLine("{\"event\":\"pintest\",\"step\":\""+String(step)+"\","+snap()+(extra.length()?","+extra:"")+"}"); }
static void pinTest(){
  int bd=biasDuty, sh=shiftState; biasSet(-1); shiftSet(-1); delay(50);
  float pb=avgV(PIN_PWM_BIAS,1.0f), ps=avgV(PIN_SHIFT,1.0f); bool pbHot=pb>=3.2f, psHot=ps>=3.2f;
  ptEmit("idle","\"pwm_bias_pad\":"+String(pb,3)+",\"shift_pad\":"+String(ps,3)+","+sdataWatch(200));
  digitalWrite(PIN_EN,LOW);  delay(300); ptEmit("en_low","");  digitalWrite(PIN_EN,HIGH); delay(300); ptEmit("en_high","");
  digitalWrite(PIN_RF,LOW);  delay(300); ptEmit("rf_low","");  digitalWrite(PIN_RF,HIGH); delay(300); ptEmit("rf_high","");
  const int fs[]={3000,4000,5000,6000,1100};
  for(int f: fs){ tuneTo(f); delay(150); char b[16]; snprintf(b,sizeof b,"tune_%d",f); ptEmit(b,""); }
  if(psHot) ptEmit("shift_skipped","\"why\":\"pad at 5 V\"");
  else { shiftSet(0); delay(300); ptEmit("shift_0",""); shiftSet(1); delay(300); ptEmit("shift_1",""); shiftSet(-1); delay(300); ptEmit("shift_released",""); }
  if(pbHot) ptEmit("bias_skipped","\"why\":\"pad at 5 V\"");
  else { const int ds[]={0,25,50,75,100}; for(int d: ds){ biasSet(d); delay(400); char b[16]; snprintf(b,sizeof b,"bias_%d",d); ptEmit(b,""); }
         biasSet(-1); delay(300); ptEmit("bias_released",""); }
  if(bd>=0) biasSet(bd); if(sh>=0) shiftSet(sh); setEN(true); tuneTo(parkMHz>0?parkMHz:4000);
  emitLine("{\"event\":\"pintest_done\"}");
}

static int laserAdcCh(){
#if defined(BOARD_HAS_PIN_REMAP)
  int gpio=digitalPinToGPIONumber(PIN_LASER);
#else
  int gpio=PIN_LASER;
#endif
  return (gpio>=1 && gpio<=10) ? gpio-1 : -1;                         // ESP32-S3: GPIO1..10 = ADC1 channel 0..9
}
static inline int fastRead(){ return fastCh>=0 ? adc1_get_raw((adc1_channel_t)fastCh) : analogRead(PIN_LASER); }
static int cmpU16(const void*a,const void*b){ return (int)*(const uint16_t*)a-(int)*(const uint16_t*)b; }
static int cmpU32(const void*a,const void*b){ uint32_t x=*(const uint32_t*)a, y=*(const uint32_t*)b; return x<y?-1:x>y?1:0; }

static void laserFast(int ms, bool raw, const char* why){
  if(fastCh==-2){ analogRead(PIN_LASER); fastCh=laserAdcCh();         // the normal path configures the pin first
    if(fastCh>=0){ int a=analogRead(PIN_LASER), b=adc1_get_raw((adc1_channel_t)fastCh); if(abs(a-b)>250) fastCh=-1; } }   // must agree, else analogRead
  ms=constrain(ms,5,400);
  uint32_t period=(uint32_t)ms*1000/FAST_MAX;                          // 0 = free-run (short captures); long ones are paced to fit the buffer
  int n=0; uint32_t t0=micros(), tEnd=t0+(uint32_t)ms*1000, next=t0;
  while(n<FAST_MAX && (int32_t)(micros()-tEnd)<0){
    if(period){ while((int32_t)(micros()-next)<0){} next+=period; }
    if((n&31)==0) fastBlk[n>>5]=micros();
    fastBuf[n++]=(uint16_t)fastRead();
  }
  uint32_t t1=micros(); if(n<64){ emitLine("{\"event\":\"laser_fast\",\"err\":\"too few samples\"}"); return; }
  float dt=(float)(t1-t0)/n;
  uint32_t maxGap=0; int nBlk=(n+31)>>5; for(int b=1;b<nBlk;b++){ uint32_t g=fastBlk[b]-fastBlk[b-1]; if(g>maxGap) maxGap=g; }
  // robust baseline (median) and noise (MAD) from a subsample; a flash is a swing away from it (see polarity below)
  static uint16_t tmp[2000]; int step=max(1,n/2000), m=0; for(int i=0;i<n && m<2000;i+=step) tmp[m++]=fastBuf[i];
  qsort(tmp,m,sizeof(uint16_t),cmpU16); int med=tmp[m/2];
  for(int i=0;i<m;i++) tmp[i]=(uint16_t)abs((int)tmp[i]-med); qsort(tmp,m,sizeof(uint16_t),cmpU16); float mad=tmp[m/2]*1.4826f;
  int thr=max((int)(6*mad),24);                                       // at least ~30 mV below the baseline
  auto tAt=[&](int i)->uint32_t{ int b=i>>5; uint32_t tb=fastBlk[b], tn=(b+1<nBlk)?fastBlk[b+1]:t1; return tb+(uint32_t)((uint64_t)(tn-tb)*(i&31)/32)-t0; };
  // a flash = lit samples; lit samples less than ~60 us apart are ONE flash (noise on a wide dip used to split it in two)
  // polarity: the line rests low and jumps UP when lit in some light (0.1 V daylight rest, 3 V flashes), and rests high and DIPS
  // in others (3.5 V indoors) - follow whichever side of the baseline swings further
  int minRaw=4095, maxRaw=0; for(int i=0;i<n;i++){ if(fastBuf[i]<minRaw) minRaw=fastBuf[i]; if(fastBuf[i]>maxRaw) maxRaw=fastBuf[i]; }
  bool up = (maxRaw-med) > (med-minRaw);
  static uint32_t pt[400]; static uint32_t pw[400]; int np=0, npAll=0, start=-1, lastOn=-1, lit=0;
  int gapS=max(2,(int)(60.0f/dt));
  auto closeRun=[&](){ npAll++; if(np<400){ pt[np]=tAt(start); pw[np]=(uint32_t)((lastOn-start+1)*dt); np++; } };
  for(int i=0;i<n;i++){
    if(up ? (int)fastBuf[i] > med+thr : (int)fastBuf[i] < med-thr){ lit++;
      if(start>=0 && i-lastOn<=gapS){ lastOn=i; continue; }
      if(start>=0) closeRun(); start=i; lastOn=i; }
  }
  if(start>=0) closeRun();
  // spacing between flashes: rate, steadiness, bursts (a gap > 5x the median spacing starts a new burst)
  static uint32_t iv[400], ivs[400]; int ni=np-1; float ivMed=0, ivMean=0, ivSd=0, burstRep=0, perBurst=0; uint32_t ivMin=0, ivMax=0; int bursts=0;
  if(ni>0){
    for(int i=0;i<ni;i++){ iv[i]=pt[i+1]-pt[i]; ivs[i]=iv[i]; ivMean+=iv[i]; } ivMean/=ni;
    for(int i=0;i<ni;i++) ivSd+=(iv[i]-ivMean)*(iv[i]-ivMean); ivSd=sqrtf(ivSd/ni);
    qsort(ivs,ni,sizeof(uint32_t),cmpU32); ivMed=ivs[ni/2]; ivMin=ivs[0]; ivMax=ivs[ni-1];
    int firstOfBurst[64]; int nb=1; firstOfBurst[0]=0;
    for(int i=0;i<ni;i++) if(iv[i]>5*ivMed && nb<64) firstOfBurst[nb++]=i+1;
    bursts=nb; if(nb>=2){ burstRep=(float)(pt[firstOfBurst[nb-1]]-pt[firstOfBurst[0]])/(nb-1); perBurst=(float)np/nb; }
  }
  static uint32_t wsrt[400]; for(int i=0;i<np;i++) wsrt[i]=pw[i]; if(np) qsort(wsrt,np,sizeof(uint32_t),cmpU32);
  float prf = ivMed>0 ? 1e6f/ivMed : 0, cv = ivMean>0 ? ivSd/ivMean : 0, burstHz = burstRep>0 ? 1e6f/burstRep : 0;
  float wMed = np ? (float)wsrt[np/2] : 0, duty = ivMed>0 ? wMed/ivMed : 0;   // a laser flash is short against its spacing; lamps are not
  const char* verdict =
      npAll<3 ? "no pulse train (steady light or nothing)" :
      (bursts>=3 && burstHz>=4 && burstHz<=50) ? "bursts (scanner-like)" :
      (duty>0.15f && prf>=90 && prf<=130) ? "mains lamp flicker (100/120 Hz, not a laser)" :
      (duty>0.15f) ? "LED/PWM flicker (wide pulses, not a laser)" :
      (cv<0.25f && prf>=4 && prf<40) ? "one pass per turn (rotating scanner-like)" :
      (cv<0.15f && prf>=40 && prf<=5000) ? "steady pulse train (gun-like)" : "irregular pulses (unclear)";
  String js="{\"event\":\"laser_fast\",\"why\":\""+String(why)+"\",\"n\":"+String(n)+",\"ms\":"+String((t1-t0)/1000.0f,1)+",\"rate_khz\":"+String(1000.0f/dt,1)+
    ",\"us_per_sample\":"+String(dt,2)+",\"max_gap_us\":"+String(maxGap)+",\"adc\":\""+String(fastCh>=0?"adc1_get_raw":"analogRead")+"\""+
    ",\"base_v\":"+String(rawV(med,DIV),3)+",\"noise_mv\":"+String(rawV((int)(mad+0.5f),DIV)*1000,1)+",\"thr_mv\":"+String(rawV(thr,DIV)*1000,1)+",\"min_v\":"+String(rawV(minRaw,DIV),3)+",\"max_v\":"+String(rawV(maxRaw,DIV),3)+",\"pol\":\""+String(up?"up":"down")+"\""+
    ",\"lit_samples\":"+String(lit)+",\"pulses\":"+String(npAll)+",\"prf_hz\":"+String(prf,1)+",\"iv_med_us\":"+String(ivMed,0)+",\"iv_min_us\":"+String(ivMin)+",\"iv_max_us\":"+String(ivMax)+
    ",\"iv_cv\":"+String(cv,3)+",\"bursts\":"+String(bursts)+",\"burst_hz\":"+String(burstHz,2)+",\"per_burst\":"+String(perBurst,1)+",\"width_med_us\":"+String(np?wsrt[np/2]:0)+",\"duty\":"+String(duty,3)+
    ",\"frame_ac\":"+String(laserAc,3)+",\"verdict\":\""+String(verdict)+"\",\"pulse_t_us\":[";
  for(int i=0;i<np && i<60;i++){ js+=String(pt[i]); if(i+1<np && i<59) js+=","; }
  js+="]}"; emitLine(js);
  if(raw){
    const int per=300; int chunks=(n+per-1)/per;
    for(int c=0;c<chunks;c++){
      int a=c*per, b=min(n,a+per);
      String r="{\"event\":\"laser_fast_raw\",\"seq\":"+String(c)+",\"of\":"+String(chunks)+",\"us_per_sample\":"+String(dt,3)+",\"v_per_count\":"+String(rawV(1000,DIV)/1000.0f,6)+",\"c\":[";
      for(int i=a;i<b;i++){ r+=String(fastBuf[i]); if(i+1<b) r+=","; }
      r+="]}"; emitLine(r); delay(2);
    }
  }
}
// DIAGNOSTICS (owner 2026-10-15): `diag` answers with everything about this board as one JSON line - on serial AND to the bridge over
// UDP - so the deck can show what Rad sees and whether it is scanning, parked, asleep or off; a heartbeat every 30 s says it is alive
// even while nothing is detected; commands also arrive over UDP (port 5005, from the bridge) so a Rad at the windshield can be asked.
static void diag(){
  String js="{\"diag\":1,\"fw\":\"roadscout_esp32 lean+ble+diag+laser2+sweep+lidar2+fast3+bias3+pintest2\",\"up_s\":"+String((millis()-bootMs)/1000)+",\"frames\":"+String(frameCount)+
    ",\"en\":"+String(digitalRead(PIN_EN))+",\"lock\":"+String(bus.locked()?1:0)+",\"cur\":"+String(curBand)+",\"n_bands\":"+String(nBands)+
    ",\"park_mhz\":"+String(parkMHz,0)+",\"margin_v\":"+String(marginV,3)+",\"k_sigma\":"+String(kSigma,1)+",\"learn\":"+String(learnFrames)+
    ",\"laser_en\":"+String(laserEn?1:0)+",\"laser_base\":"+String(laserBase,3)+",\"laser_ac\":"+String(laserAc,3)+",\"laser_duty\":"+String(laserDuty,2)+",\"laser_blind\":"+String(laserBlind?1:0)+",\"lidar_en\":"+String(lidarEn?1:0)+",\"lidar_floor\":"+String(lidarFloor,3)+",\"lidar_dev\":"+String(lidarDev,3)+",\"lidar_thr\":"+String(lidarThr,3)+
    ",\"lidar_k\":"+String(LIDAR_K,1)+",\"lidar_min\":"+String(LIDAR_MIN,2)+",\"lidar_margin\":"+String(LIDAR_MARGIN,2)+",\"lidar_learn\":"+String(LIDAR_LEARN,3)+",\"lidar_devlearn\":"+String(LIDAR_DEV_LEARN,3)+",\"lidar_cap\":"+String(lidarCapture?1:0)+",\"fast_auto\":"+String(fastAuto?1:0)+",\"fast_trig\":"+String(fastTrig,2)+",\"sim\":"+String(simOn?1:0)+",\"json\":"+String(jsonOn?1:0)+",\"mon\":"+String(monOn?1:0)+
    ",\"alert\":"+String(alertOn?1:0)+",\"bias_duty\":"+String(biasDuty)+",\"shift\":"+String(shiftState)+",\"alert_band\":\""+String(alertBand)+"\",\"wifi_want\":"+String(wifiWant?1:0)+",\"wifi_up\":"+String(wifiUp?1:0)+
    ",\"ssid\":\""+String(wifiUp?WiFi.SSID():String(""))+"\",\"ip\":\""+String(wifiUp?WiFi.localIP().toString():String(""))+"\",\"rssi_dbm\":"+String(wifiUp?WiFi.RSSI():0)+
    ",\"nets\":[\""+String(ssid)+"\",\""+String(ssid2)+"\"],\"udp\":\""+udpIP.toString()+":"+String(udpPort)+"\",\"ble\":"+String(bleConn?1:0)+",\"heap\":"+String(ESP.getFreeHeap())+",\"bands\":[";
  for(int i=0;i<nBands;i++){ Band& b=bands[i]; float t=marginV; if(kSigma*b.dev>t)t=kSigma*b.dev;
    js+=String(i?",":"")+"{\"slot\":"+String(i)+",\"name\":\""+String(b.name[0]?b.name:"untuned")+"\",\"mhz\":"+String(b.freqMHz,1)+",\"base\":"+String(b.base,3)+",\"dev\":"+String(b.dev,3)+",\"thr\":"+String(t,3)+"}"; }
  js+="]}"; emitLine(js); }
static void heartbeat(){ if(millis()-lastHb<30000) return; lastHb=millis();
  emitLine(String("{\"event\":\"hb\",\"up_s\":")+String((millis()-bootMs)/1000)+",\"frames\":"+String(frameCount)+",\"lock\":"+String(bus.locked()?1:0)+",\"alert\":"+String(alertOn?1:0)+",\"wifi\":"+String(wifiUp?1:0)+",\"heap\":"+String(ESP.getFreeHeap())+"}"); }
static void udpCommands(){ if(!wifiUp) return; int n=udp.parsePacket(); if(n<=0) return; int len=udp.read(udpCmd,sizeof(udpCmd)-1); if(len<=0) return; udpCmd[len]=0;
  String c(udpCmd); c.trim(); if(c.length()) handle(c); }
static void doFrame(){
  Band& b = bands[curBand];
  if(b.bits>0 && b.rawWord){ bus.sendAndWait(b.rawWord,b.bits); delay(PLL_SETTLE_MS); }
  else if(b.freqMHz>0){ tuneTo(b.freqMHz); delay(PLL_SETTLE_MS); }
  // else: stay parked (no retune)
  bool lock = bus.locked();                                   // always read the real LD
  const char* bn = b.name[0] ? b.name : "untuned";

  float pulseThr = (b.base>0?b.base:1.0f) + 0.20f;            // count only excursions above the floor
  Burst rs=burst(PIN_RSSI,100,DIV,pulseThr);
  int lsRaw=0; Burst ls=laserBurst(PIN_LASER,30,DIV,LASER_JUMP,&lsRaw);
  float af=readVcal(PIN_AF,1.0f), vt=readVcal(PIN_VTUNE,VTR);
  if(simOn){ rs.mx+=simRssi; rs.mean+=simRssi*0.3f; ls.mx+=simLaser; if(simLaser>LASER_JUMP) ls.pulses+=LASER_MIN_PULSES+3; }

  // adaptive baselines (track when quiet)
  // CFAR on the frame PEAK: base = mean of rs.mx, dev = mean-abs-deviation of rs.mx
  // (true noise spread, not the peak-over-floor). Threshold = base + kSigma*dev. Stays
  // tight + consistent because dev tracks how much the peak actually jitters, ~0.04 V here.
  if(b.base<=0){ b.base=rs.mx; b.dev=0.03f; }
  float d = rs.mx - b.base;                                         // this frame's peak vs the mean peak
  float thr = marginV; if(kSigma*b.dev > thr) thr = kSigma*b.dev;
  bool learning = (learnFrames>0);
  bool rssiHit = !learning && d > thr;
  if(!rssiHit){ b.base += 0.02f*d; b.dev += 0.05f*(fabsf(d) - b.dev); if(b.dev<0.008f) b.dev=0.008f; }
  if(rssiHit) b.persist++; else b.persist=0;
  b.voteV = d;

  laserBase += 0.05f*(ls.mean-laserBase);                          // ambient light level: always learns, never the trigger
  laserAc = ls.mx - ls.mean;                                        // pulse excursion inside this window
  laserBlind = lsRaw > LASER_BLIND_RAW;                             // saturated by ambient light: report it, do not alert
  laserDuty = laserN>0 ? (float)ls.pulses/laserN : 0;               // share of the window above mean+jump: flicker ~0.4-0.6, lidar pulses small
  if(simOn && simLaser>LASER_JUMP) laserDuty = 0.05f;
  bool laserHit = !laserBlind && laserAc > LASER_JUMP && ls.pulses >= LASER_MIN_PULSES && laserDuty <= LASER_MAX_DUTY;
  if(laserHit) laserPersist++; else laserPersist=0;
  if(lidarFloor<0){ lidarFloor=laserAc; lidarDev=0.02f; }                // (re)learn from the first window
  lidarThr = fmaxf(LIDAR_MIN, lidarFloor + fmaxf(LIDAR_MARGIN, LIDAR_K*lidarDev));
  bool lidarHit = !laserBlind && !simOn && laserAc > lidarThr && laserDuty > LASER_MAX_DUTY;   // well over the learned floor + sustained (mostly-on)
  if(!laserBlind && !simOn){ lidarDev += LIDAR_DEV_LEARN*(fabsf(laserAc-lidarFloor)-lidarDev);
    lidarFloor += (lidarHit ? LIDAR_LEARN/LIDAR_LEARN_HIT_DIV : LIDAR_LEARN)*(laserAc-lidarFloor); }
  if(lidarHit) lidarPersist++; else lidarPersist=0;
  if(laserRawWant){ laserRawWant=false; laserRawDump("asked"); }
  if(lidarCapture && lidarHit && lidarPersist==1 && millis()-lidarCapAt>5000){ lidarCapAt=millis(); laserRawDump("lidar_hit"); }
  if(fastAuto && !simOn && laserAc>fastTrig && millis()-fastAt>4000){ fastAt=millis(); laserFast(400,false,"auto"); }   // the laser line moved: time it

  const char* src="-"; const char* cls="clear"; bool alert=false;
  if(laserEn && laserPersist>=LASER_PERSIST){ alert=true; src="laser"; cls="laser"; }       // gun: short low-duty pulse train
  else if(lidarEn && lidarPersist>=LIDAR_PERSIST){ alert=true; src="lidar"; cls="lidar"; }   // scanner / other vehicle lidar: sustained flood
  else if(b.persist>=RSSI_PERSIST){ alert=true; src="rssi"; cls = rs.pulses>5 ? "pulsed" : "radar"; }

  // alert start/end tracking + band vote
  if(alert){
    if(!alertOn){ alertOn=true; alertStart=millis(); strncpy(alertBand,bn,7); strncpy(alertSrc,src,7); alertPeak=d;
      Serial.printf("{\"event\":\"alert_start\",\"band\":\"%s\",\"src\":\"%s\",\"class\":\"%s\"}\n",alertBand,src,cls); }
    else if(d > alertPeak+0.05f){ alertPeak=d; strncpy(alertBand,bn,7); }   // band vote: strongest slot wins
    clearRun=0;
  } else if(alertOn){
    if(++clearRun>=ALERT_END_FRAMES){ alertOn=false;
      Serial.printf("{\"event\":\"alert_end\",\"band\":\"%s\",\"src\":\"%s\",\"dur_ms\":%lu,\"peak_v\":%.3f}\n",alertBand,alertSrc,(unsigned long)(millis()-alertStart),alertPeak); }
  }

  emit(bn,lock,rs,ls,af,vt,alert,src,cls);
  // RGB LED: red alert, green clear (Nano ESP32 LEDs are active LOW)
  digitalWrite(LED_RED, alert?LOW:HIGH); digitalWrite(LED_GREEN, alert?HIGH:LOW);
  digitalWrite(LED_BLUE, bleConn?LOW:HIGH);                                   // blue = phone app connected
  static uint32_t lastBle=0; static bool bleLastAlert=false;                  // push to the phone app
  if(bleConn && (alert!=bleLastAlert || millis()-lastBle>=1000)){
    lastBle=millis(); bleLastAlert=alert;
    char bl[96]; snprintf(bl,sizeof bl,"%s %s rssi=%.2f lock=%d %s\n", bn, alert?"ALERT":"clear", rs.mean, lock?1:0, alert?cls:"-");
    bleNotify(bl);
  }

  if(learnFrames>0 && --learnFrames==0){ saveNVS(); Serial.println("{\"event\":\"autotune_done\"}"); }
  if(sweepAuto && nBands>0) curBand=(curBand+1)%nBands;
}

// ---------------- persistence ----------------
static void saveNVS(){ prefs.begin("radar",false);
  prefs.putInt("nb",nBands); for(int i=0;i<nBands;i++){ char k[8]; snprintf(k,8,"n%d",i); prefs.putBytes(k,&bands[i],sizeof(Band)); }
  prefs.putFloat("mg",marginV); prefs.putDouble("pk",parkMHz); prefs.putFloat("ks",kSigma); prefs.putBool("le",laserEn); prefs.putBool("li",lidarEn);
  prefs.putFloat("lk",LIDAR_K); prefs.putFloat("lmn",LIDAR_MIN); prefs.putFloat("lmg",LIDAR_MARGIN); prefs.putFloat("lla",LIDAR_LEARN); prefs.putFloat("ldv",LIDAR_DEV_LEARN); prefs.putBool("lcp",lidarCapture); prefs.putBool("lfa",fastAuto); prefs.putFloat("lft",fastTrig);
  prefs.putString("ss",ssid); prefs.putString("pw",pass); prefs.putString("ss2",ssid2); prefs.putString("pw2",pass2); prefs.putBool("ww",wifiWant); prefs.putUInt("uip",(uint32_t)udpIP); prefs.putUShort("up",udpPort); prefs.end(); Serial.println("{\"event\":\"save\"}"); }
static void loadNVS(){ prefs.begin("radar",true);
  nBands=prefs.getInt("nb",0); if(nBands<0||nBands>MAX_BANDS) nBands=0;
  for(int i=0;i<nBands;i++){ char k[8]; snprintf(k,8,"n%d",i); prefs.getBytes(k,&bands[i],sizeof(Band)); }
  marginV=prefs.getFloat("mg",0.10f); parkMHz=prefs.getDouble("pk",4000.0); kSigma=prefs.getFloat("ks",6.0f); laserEn=prefs.getBool("le",false); lidarEn=prefs.getBool("li",false);
  LIDAR_K=prefs.getFloat("lk",5.0f); LIDAR_MIN=prefs.getFloat("lmn",0.50f); LIDAR_MARGIN=prefs.getFloat("lmg",0.30f); LIDAR_LEARN=prefs.getFloat("lla",0.02f); LIDAR_DEV_LEARN=prefs.getFloat("ldv",0.10f); lidarCapture=prefs.getBool("lcp",false); fastAuto=prefs.getBool("lfa",false); fastTrig=prefs.getFloat("lft",0.08f);
  String s=prefs.getString("ss",""); s.toCharArray(ssid,33); String p=prefs.getString("pw",""); p.toCharArray(pass,65);
  String s2=prefs.getString("ss2",""); s2.toCharArray(ssid2,33); String p2=prefs.getString("pw2",""); p2.toCharArray(pass2,65); wifiWant=prefs.getBool("ww",false);
  udpIP=IPAddress(prefs.getUInt("uip",(uint32_t)IPAddress(100,100,233,56))); udpPort=prefs.getUShort("up",5005); prefs.end(); }

static bool wifiTry(const char* s,const char* p){ if(!s[0]) return false; WiFi.begin(s,p); uint32_t t0=millis();
  while(WiFi.status()!=WL_CONNECTED && millis()-t0<8000) delay(200); return WiFi.status()==WL_CONNECTED; }
static void wifiConnect(){ if(!ssid[0] && !ssid2[0]){ Serial.println("{\"event\":\"wifi\",\"err\":\"no ssid\"}"); return; }
  WiFi.mode(WIFI_STA); wifiRetryAt=millis()+30000;
  wifiUp=wifiTry(ssid,pass) || wifiTry(ssid2,pass2);                       // the first network, then the deck's own
  if(wifiUp){ udp.begin(udpPort); Serial.printf("{\"event\":\"wifi\",\"ip\":\"%s\",\"udp\":\"%s:%u\"}\n",WiFi.localIP().toString().c_str(),udpIP.toString().c_str(),udpPort); }
  else Serial.println("{\"event\":\"wifi\",\"err\":\"no connect\"}"); }

// ---------------- BLE (Nordic UART Service: notify alerts + accept commands) ----------------
#define NUS_SVC "6e400001-b5a3-f393-e0a9-e50e24dcca9e"
#define NUS_RX  "6e400002-b5a3-f393-e0a9-e50e24dcca9e"
#define NUS_TX  "6e400003-b5a3-f393-e0a9-e50e24dcca9e"
BLEServer* bleSrv=nullptr; BLECharacteristic* bleTx=nullptr;   // bleConn declared above (doFrame uses it)
volatile bool blePending=false; String blePendingCmd="";
class BleSrvCB: public BLEServerCallbacks {
  void onConnect(BLEServer* s) override { bleConn=true; }
  void onDisconnect(BLEServer* s) override { bleConn=false; BLEDevice::startAdvertising(); }
};
class BleRxCB: public BLECharacteristicCallbacks {
  void onWrite(BLECharacteristic* c) override { String v=c->getValue().c_str(); v.trim(); if(v.length()){ blePendingCmd=v; blePending=true; } }
};
static void bleSetup(){
  BLEDevice::init("RoadScout-Radar");
  bleSrv=BLEDevice::createServer(); bleSrv->setCallbacks(new BleSrvCB());
  BLEService* svc=bleSrv->createService(NUS_SVC);
  bleTx=svc->createCharacteristic(NUS_TX, BLECharacteristic::PROPERTY_NOTIFY); bleTx->addDescriptor(new BLE2902());
  BLECharacteristic* rx=svc->createCharacteristic(NUS_RX, BLECharacteristic::PROPERTY_WRITE | BLECharacteristic::PROPERTY_WRITE_NR);
  rx->setCallbacks(new BleRxCB()); svc->start();
  BLEAdvertising* adv=BLEDevice::getAdvertising(); adv->addServiceUUID(NUS_SVC); adv->setScanResponse(true); adv->start();
}
static void bleNotify(const char* s){ if(bleConn && bleTx){ bleTx->setValue((uint8_t*)s, strlen(s)); bleTx->notify(); } }

// ---------------- commands ----------------
String cmd;
static void handle(String c){ c.trim(); if(!c.length())return;
  if(c=="r"){ setEN(true); Serial.println("EN+RF HIGH"); }
  else if(c=="p"){ setEN(false); Serial.println("EN LOW"); }
  else if(c=="i"){ pll.init(); Serial.println("MAX2870 init"); }
  else if(c.startsWith("f ")){ tuneTo(c.substring(2).toFloat()); Serial.printf("tune %.1f lock=%d\n",pll.factual/1e6,bus.locked()); }
  else if(c.startsWith("park ")){ parkMHz=c.substring(5).toFloat(); tuneTo(parkMHz); Serial.printf("park %.0f\n",parkMHz); }
  else if(c.startsWith("sweep ")){ float a,b,s; sscanf(c.c_str(),"sweep %f %f %f",&a,&b,&s); if(s<1)s=25;
    // BAND CALIBRATION (2026-10-15): park the LO on each step and take the frame PEAK (a 40 ms burst, like a real frame - a CW/FMCW
    // source such as a 24 GHz presence sensor shows as a raised peak); every step and the best step go out as JSON events on serial
    // AND UDP so the deck can run the sweep with Rad at the windshield and read the answer from the bridge's event log.
    float bestM=0,bestV=-1,sum=0; int n=0; sweepAuto=false;
    for(float m=a;m<=b;m+=s){ tuneTo(m); delay(15); Burst sv=burst(PIN_RSSI,40,DIV,9.9f); sum+=sv.mx; n++;
      if(sv.mx>bestV){bestV=sv.mx;bestM=m;}
      emitLine(String("{\"event\":\"sweep\",\"mhz\":")+String(m,0)+",\"lock\":"+String(bus.locked()?1:0)+",\"rssi\":"+String(sv.mean,3)+",\"peak\":"+String(sv.mx,3)+"}"); }
    emitLine(String("{\"event\":\"sweep_done\",\"from\":")+String(a,0)+",\"to\":"+String(b,0)+",\"step\":"+String(s,0)+",\"best_mhz\":"+String(bestM,0)+",\"best_peak\":"+String(bestV,3)+",\"mean_peak\":"+String(n?sum/n:0,3)+"}");
    sweepAuto=true; }
  else if(c.startsWith("sf ")){ int sl; float mhz; char nm[8]={0}; sscanf(c.c_str(),"sf %d %f %7s",&sl,&mhz,nm);
    if(sl>=0&&sl<MAX_BANDS){ if(sl>=nBands)nBands=sl+1; bands[sl]={}; strncpy(bands[sl].name,nm[0]?nm:"?",7); bands[sl].freqMHz=mhz; Serial.printf("slot %d = %.1f MHz %s\n",sl,mhz,bands[sl].name);
      emitLine(String("{\"event\":\"slot\",\"slot\":")+String(sl)+",\"mhz\":"+String(mhz,1)+",\"name\":\""+String(bands[sl].name)+"\"}"); } }
  else if(c.startsWith("s ")){ int sl,bits; unsigned long hex; char nm[8]={0}; sscanf(c.c_str(),"s %d %lx %d %7s",&sl,&hex,&bits,nm);
    if(sl>=0&&sl<MAX_BANDS){ if(sl>=nBands)nBands=sl+1; bands[sl]={}; strncpy(bands[sl].name,nm[0]?nm:"?",7); bands[sl].rawWord=hex; bands[sl].bits=bits; Serial.printf("slot %d raw=0x%lx bits=%d %s\n",sl,hex,bits,bands[sl].name);} }
  else if(c.startsWith("del ")){ int sl=c.substring(4).toInt(); if(sl>=0&&sl<nBands){ for(int i=sl;i<nBands-1;i++)bands[i]=bands[i+1]; nBands--; Serial.printf("deleted %d\n",sl);} }
  else if(c=="band list"){ Serial.printf("bands=%d auto=%d park=%.0f\n",nBands,sweepAuto,parkMHz); for(int i=0;i<nBands;i++) Serial.printf(" [%d] %s f=%.1f raw=0x%lx bits=%d\n",i,bands[i].name,bands[i].freqMHz,bands[i].rawWord,bands[i].bits); }
  else if(c=="band auto"){ sweepAuto=true; Serial.println("sweep auto"); }
  else if(c.startsWith("band ")){ curBand=c.substring(5).toInt(); sweepAuto=false; Serial.printf("park on slot %d\n",curBand); }
  else if(c=="cal"||c=="autotune"){ int n=nBands>0?nBands:1; for(int i=0;i<n;i++){bands[i].base=0;bands[i].dev=0;bands[i].persist=0;} laserBase=0.12f; learnFrames=60; Serial.println("{\"event\":\"autotune\",\"relearn_frames\":60}"); }
  else if(c.startsWith("sens ")){ kSigma=c.substring(5).toFloat(); if(kSigma<1)kSigma=1; Serial.printf("kSigma=%.1f\n",kSigma); saveNVS(); }
  else if(c.startsWith("floor ")){ marginV=c.substring(6).toFloat(); Serial.printf("floor=%.3f V\n",marginV); saveNVS(); }
  else if(c=="tune"){ int n=nBands>0?nBands:1; Serial.printf("kSigma=%.1f floor=%.3f laser=%d learn=%d\n",kSigma,marginV,laserEn,learnFrames);
    for(int i=0;i<n;i++){ float t=marginV; if(kSigma*bands[i].dev>t)t=kSigma*bands[i].dev; Serial.printf(" [%d]%s base=%.3f dev=%.3f thr=%.3f\n",i,bands[i].name[0]?bands[i].name:"untuned",bands[i].base,bands[i].dev,t); } }
  else if(c=="laser on"){ laserEn=true; saveNVS(); Serial.println("laser ON (pulse rule: peak over window mean > LASER_JUMP, >=2 samples, duty <= 25%, 2 frames; 'blinded' when saturated)"); }
  else if(c=="laser off"){ laserEn=false; saveNVS(); Serial.println("laser OFF"); }
  else if(c=="lidar on"){ lidarEn=true; saveNVS(); Serial.println("lidar ON (adaptive: excursion > max(min, floor + max(margin, k*dev)), duty > 25%, 4 frames; class 'lidar', separate from the gun)"); }
  else if(c=="lidar off"){ lidarEn=false; saveNVS(); Serial.println("lidar OFF"); }
  else if(c=="lidar"){ Serial.printf("lidar %s floor=%.3f dev=%.3f thr=%.3f | k=%.1f min=%.2f margin=%.2f learn=%.3f devlearn=%.3f capture=%d\n",lidarEn?"ON":"OFF",lidarFloor,lidarDev,lidarThr,LIDAR_K,LIDAR_MIN,LIDAR_MARGIN,LIDAR_LEARN,LIDAR_DEV_LEARN,lidarCapture?1:0); }
  else if(c.startsWith("lidar k ")){ LIDAR_K=constrain(c.substring(8).toFloat(),1.0f,30.0f); saveNVS(); Serial.printf("lidar k %.1f\n",LIDAR_K); }
  else if(c.startsWith("lidar min ")){ LIDAR_MIN=constrain(c.substring(10).toFloat(),0.05f,4.0f); saveNVS(); Serial.printf("lidar min %.2f V\n",LIDAR_MIN); }
  else if(c.startsWith("lidar margin ")){ LIDAR_MARGIN=constrain(c.substring(13).toFloat(),0.0f,4.0f); saveNVS(); Serial.printf("lidar margin %.2f V\n",LIDAR_MARGIN); }
  else if(c.startsWith("lidar learn ")){ LIDAR_LEARN=constrain(c.substring(12).toFloat(),0.001f,0.5f); saveNVS(); Serial.printf("lidar learn %.3f per frame\n",LIDAR_LEARN); }
  else if(c.startsWith("lidar devlearn ")){ LIDAR_DEV_LEARN=constrain(c.substring(15).toFloat(),0.001f,0.5f); saveNVS(); Serial.printf("lidar devlearn %.3f per frame\n",LIDAR_DEV_LEARN); }
  else if(c=="lidar relearn"){ lidarFloor=-1; Serial.println("lidar: relearning the floor from the next window"); }
  else if(c=="lidar capture on"){ lidarCapture=true; saveNVS(); Serial.println("lidar capture ON: the window that starts each would-be hit is dumped (event laser_raw)"); }
  else if(c=="lidar capture off"){ lidarCapture=false; saveNVS(); Serial.println("lidar capture OFF"); }
  else if(c=="laser raw"){ laserRawWant=true; Serial.println("laser raw: dumping the next window"); }
  else if(c=="bias off"){ biasSet(-1); Serial.println("PWM_BIAS high-impedance"); }
  else if(c=="bias read"){ Serial.printf("BIAS pad %.3f V (duty %d%%)\n", biasReadV(), biasDuty); emitLine("{\"event\":\"bias\",\"duty\":"+String(biasDuty)+",\"shift\":"+String(shiftState)+",\"bias_v\":"+String(biasReadV(),3)+","+sdataWatch(100)+"}"); }
  else if(c.startsWith("bias ")){ biasSet(c.substring(5).toInt()); Serial.printf("PWM_BIAS %d%%\n",biasDuty); emitLine("{\"event\":\"bias\",\"duty\":"+String(biasDuty)+",\"shift\":"+String(shiftState)+",\"bias_v\":"+String(biasReadV(),3)+"}"); }
  else if(c=="pintest"){ pinTest(); }
  else if(c=="sdata"){ emitLine("{\"event\":\"sdata\","+sdataWatch(300)+"}"); }
  else if(c=="shift off"){ shiftSet(-1); Serial.println("SHIFT high-impedance"); }
  else if(c=="shift 0"||c=="shift 1"){ shiftSet(c.endsWith("1")?1:0); Serial.printf("SHIFT %d\n",shiftState); }
  else if(c=="laser fast auto on"){ fastAuto=true; saveNVS(); Serial.printf("laser fast auto ON (capture when the frame excursion > %.2f V, every 4 s at most)\n",fastTrig); }
  else if(c=="laser fast auto off"){ fastAuto=false; saveNVS(); Serial.println("laser fast auto OFF"); }
  else if(c.startsWith("laser fast trig ")){ fastTrig=constrain(c.substring(16).toFloat(),0.01f,3.0f); saveNVS(); Serial.printf("laser fast trig %.2f V\n",fastTrig); }
  else if(c.startsWith("laser fast")){ String a=c.substring(10); a.trim(); int ms=a.toInt(); if(ms<=0) ms=150; laserFast(ms, a.indexOf("raw")>=0, "asked"); }
  else if(c.startsWith("sim rssi ")){ simRssi=c.substring(9).toFloat(); simOn=true; Serial.printf("sim rssi %.2f\n",simRssi); }
  else if(c.startsWith("sim laser ")){ simLaser=c.substring(10).toFloat(); simOn=true; Serial.printf("sim laser %.2f\n",simLaser); }
  else if(c=="sim off"){ simOn=false; simRssi=simLaser=0; Serial.println("sim off"); }
  else if(c.startsWith("wifi on")){ wifiWant=true; wifiConnect(); }
  else if(c=="wifi off"){ wifiWant=false; wifiUp=false; WiFi.disconnect(true); Serial.println("wifi off"); }
  else if(c.startsWith("wifi ")||c.startsWith("wifi2 ")){                 // wifi <ssid>|<pass>  (a '|' keeps names with spaces whole; a space still works)
    bool two=c.startsWith("wifi2 "); String rest=c.substring(two?6:5); rest.trim(); int cut=rest.indexOf('|'); if(cut<0) cut=rest.indexOf(' ');
    String s=cut<0?rest:rest.substring(0,cut), p=cut<0?String(""):rest.substring(cut+1); s.trim(); p.trim();
    s.toCharArray(two?ssid2:ssid,33); p.toCharArray(two?pass2:pass,65); Serial.printf("%s set: %s\n",two?"ssid2":"ssid",two?ssid2:ssid); }
  else if(c.startsWith("udp ")){ int a,b,d,e,pt; if(sscanf(c.c_str(),"udp %d.%d.%d.%d %d",&a,&b,&d,&e,&pt)==5){ udpIP=IPAddress(a,b,d,e); udpPort=pt; Serial.printf("udp %s:%d\n",udpIP.toString().c_str(),udpPort);} }
  else if(c=="net"){ Serial.printf("wifi=%d up=%d ip=%s ssid=%s ssid2=%s on=%s udp=%s:%d  ble=\"RoadScout-Radar\" conn=%d\n",wifiWant,wifiUp,wifiUp?WiFi.localIP().toString().c_str():"-",ssid,ssid2,wifiUp?WiFi.SSID().c_str():"-",udpIP.toString().c_str(),udpPort,bleConn); }
  else if(c=="mon"){ monOn=!monOn; Serial.printf("mon=%d\n",monOn); }
  else if(c=="json"){ jsonOn=!jsonOn; Serial.printf("json=%d\n",jsonOn); }
  else if(c=="save"){ saveNVS(); }
  else if(c=="load"){ loadNVS(); Serial.println("loaded"); }
  else if(c=="wipe"){ prefs.begin("radar",false); prefs.clear(); prefs.end(); nBands=0; Serial.println("wiped"); }
  else if(c=="diag"){ diag(); }
  else if(c=="help"){ Serial.println("r p i f<MHz> park sweep sf s del band cal sens sim wifi udp net mon json save load wipe diag laser lidar bias shift"); }
  else Serial.printf("? %s\n",c.c_str());
}

void setup(){
  Serial.begin(115200); uint32_t w=millis(); while(!Serial&&millis()-w<2500){}
  pinMode(PIN_EN,OUTPUT); pinMode(PIN_RF,OUTPUT);
  pinMode(LED_RED,OUTPUT); pinMode(LED_GREEN,OUTPUT); pinMode(LED_BLUE,OUTPUT);
  digitalWrite(LED_RED,HIGH); digitalWrite(LED_GREEN,HIGH); digitalWrite(LED_BLUE,HIGH);
  analogReadResolution(12); analogSetAttenuation(ADC_11db);
  bus.begin(); setEN(true); pll.init(); tuneTo(parkMHz);
  loadNVS();
  if(wifiWant) wifiConnect();
  bleSetup();
  bootMs=millis(); emitLine("{\"event\":\"boot\",\"fw\":\"roadscout_esp32 lean+ble+diag\"}");
  Serial.println("cmds: help");
}

void loop(){
  while(Serial.available()){ char ch=Serial.read(); if(ch=='\n'||ch=='\r'){ handle(cmd); cmd=""; } else cmd+=ch; }
  if(blePending){ blePending=false; String c=blePendingCmd; blePendingCmd=""; handle(c); }   // commands from the phone app
  if(wifiWant && WiFi.status()!=WL_CONNECTED){ wifiUp=false; if(millis()>wifiRetryAt) wifiConnect(); }   // dropped: try again every 30 s
  // 2026-10-19: the first network (TechUP Huntsville) is preferred. On the fallback (DeckNet), look for it every 2 min and move back
  // when it is in range - DeckNet is only for when there is no other WiFi. (The scan pauses the radar loop for ~2 s, only on the fallback.)
  static uint32_t lastPrefer=0;
  if(wifiWant && wifiUp && ssid[0] && ssid2[0] && WiFi.SSID()!=String(ssid) && millis()-lastPrefer>120000){ lastPrefer=millis();
    int n=WiFi.scanNetworks(); bool seen=false; for(int i=0;i<n && !seen;i++) if(WiFi.SSID(i)==String(ssid)) seen=true; WiFi.scanDelete();
    if(seen){ Serial.printf("{\"event\":\"wifi\",\"prefer\":\"%s\"}\n",ssid); WiFi.disconnect(); wifiUp=false; wifiConnect(); } }
  udpCommands(); heartbeat();
  doFrame(); frameCount++;
}
