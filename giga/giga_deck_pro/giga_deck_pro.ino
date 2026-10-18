/*
 * MAKER DECK PRO - Arduino GIGA R1 WiFi + GIGA Display Shield (480x800 IPS)
 * ---------------------------------------------------------------------------
 * Touch-navigable terminal for the Scrapwired maker deck. A bottom tab bar
 * switches between full-screen views:
 *   HOME    - deck-hub stats (uptime, Wi-Fi AP, RAM, loop rate, devices)
 *   DEVICES - live status of GPS / RADAR / NODE
 *   GPS     - large GPS readout (fix, sats, position, alt, speed)
 *   MIC     - onboard PDM microphone: live VU meter + waveform, and a
 *             REC->Pi button that streams raw 16-bit/16kHz PCM over USB to
 *             the Pi 5 (deckhub records it as WAV via mic_receiver.py)
 *   SNIFF   - passive UART sniffer on Serial4 (D15 RX), HEX/TEXT view, ->Pi
 *             stream, and PIN ID: three probe wires (A=D15 B=D22 C=D24) are
 *             watched at once while a target boots to find its TX pin + baud
 *   LOG     - scrolling event terminal
 *
 * Devices:  GPS NMEA 9600 Serial1(D0/D1) | RADAR digital D2 | NODE Serial3 115k
 * Libraries: Arduino_GigaDisplay_GFX, Arduino_GigaDisplayTouch, PDM (core)
 * Build: arduino-cli compile -b arduino:mbed_giga:giga ./giga_deck_pro
 */
#include "Arduino_GigaDisplay_GFX.h"
#include "Arduino_GigaDisplayTouch.h"
#include <PDM.h>
#include "mbed_stats.h"
#include "pinDefinitions.h"     // digitalPinToPinName() for raw GPIO reads (PIN ID)

#define HUB_WIFI 1
#if HUB_WIFI
  #include <WiFi.h>
  static const char* AP_SSID = "MakerDeck-GIGA";
  static const char* AP_PASS = "makerdeck";
#endif

enum DevState { DS_WAIT, DS_OK, DS_WARN, DS_ERR };
enum Tab { T_HOME, T_DEV, T_GPS, T_MIC, T_SNIFF, T_RADAR, T_LOG, T_COUNT };

GigaDisplay_GFX gfx;
Arduino_GigaDisplayTouch touch;

static const int W = 800, H = 480;
static const int HDR = 34;
static const int TAB_H = 46;           // bottom tab bar
static const int CY = HDR + 1;         // content top
static const int CH = H - HDR - TAB_H - 2;  // content height

static inline uint16_t rgb(uint8_t r, uint8_t g, uint8_t b){
  return (uint16_t)(((r & 0xF8) << 8) | ((g & 0xFC) << 3) | (b >> 3));
}
static const uint16_t C_BG=rgb(5,8,16), C_PANEL=rgb(14,20,32), C_BAR=rgb(10,16,28);
static const uint16_t C_LINE=rgb(28,54,82), C_CYAN=rgb(47,240,255), C_MAG=rgb(255,65,207);
static const uint16_t C_OK=rgb(120,230,90), C_WARN=rgb(255,177,43), C_ERR=rgb(255,70,70);
static const uint16_t C_FG=rgb(227,238,255), C_MUT=rgb(120,144,172), C_VIO=rgb(154,123,255);
static const uint16_t C_TABON=rgb(20,34,52);

static int tab = T_HOME;
static bool tabChanged = true;

// -------- devices (same registry as the dashboard) --------
struct Device { const char* name; char iface[16]; uint32_t lastRx, bytes; DevState state; char l1[26], l2[26]; };
Device dev[3];
#define DEV_GPS 0
#define DEV_RADAR 1
#define DEV_NODE 2

static const int TLINES=26, TWIDTH=54;
char term[TLINES][TWIDTH]; int termHead=0; bool termDirty=true;
static void tlog(const char* tag, const char* msg){
  char* d=term[termHead]; uint32_t s=millis()/1000;
  snprintf(d,TWIDTH,"%3lu %-4s %s",(unsigned long)s,tag,msg);
  termHead=(termHead+1)%TLINES; termDirty=true;
}

uint32_t loopCnt=0, loopHz=0, lastHzMs=0, freeHeap=0;
char hubIP[20]="---"; bool apUp=false;
static uint32_t mbedFreeHeap(){ mbed_stats_heap_t h; mbed_stats_heap_get(&h); return (uint32_t)(h.reserved_size-h.current_size); }
static void initDev(int i,const char* name,const char* iface){
  dev[i].name=name; strncpy(dev[i].iface,iface,sizeof(dev[i].iface)-1); dev[i].iface[sizeof(dev[i].iface)-1]=0;
  dev[i].lastRx=0; dev[i].bytes=0; dev[i].state=DS_WAIT; strcpy(dev[i].l1,"no data"); dev[i].l2[0]=0;
}

// -------- GPS NMEA --------
struct GPS { bool valid; int fixQual, sats; double lat, lon, altM, speedKn; char utc[9]; } gps;
char nmea[84]; int nmeaLen=0; UART* gpsPort=nullptr; int gpsPortIdx=-1;
static double nmeaCoord(const char* v,const char* hemi){ if(!*v) return 0; double raw=atof(v); int deg=(int)(raw/100); double d=deg+(raw-deg*100.0)/60.0; return (hemi[0]=='S'||hemi[0]=='W')?-d:d; }
static int splitFields(char* s,char* f[],int maxf){ int n=0; f[n++]=s; for(char* p=s;*p&&n<maxf;p++) if(*p==','){*p=0;f[n++]=p+1;} return n; }
static void gpsSentence(char* s){
  for(char* p=s;*p;p++) if(*p=='*'){*p=0;break;}
  char* f[20]; int n=splitFields(s,f,20); const char* t=f[0]+3;
  if(!strncmp(t,"GGA",3)&&n>=10){ gps.fixQual=atoi(f[6]); gps.sats=atoi(f[7]); gps.altM=atof(f[9]);
    gps.lat=nmeaCoord(f[2],f[3]); gps.lon=nmeaCoord(f[4],f[5]);
    if(f[1][0]){ gps.utc[0]=f[1][0];gps.utc[1]=f[1][1];gps.utc[2]=':';gps.utc[3]=f[1][2];gps.utc[4]=f[1][3];gps.utc[5]=':';gps.utc[6]=f[1][4];gps.utc[7]=f[1][5];gps.utc[8]=0; }
  } else if(!strncmp(t,"RMC",3)&&n>=8){ bool was=gps.valid; gps.valid=(f[2][0]=='A');
    gps.lat=nmeaCoord(f[3],f[4]); gps.lon=nmeaCoord(f[5],f[6]); gps.speedKn=atof(f[7]);
    if(gps.valid&&!was) tlog("GPS","fix acquired"); if(!gps.valid&&was) tlog("GPS","fix lost"); }
}
static char ddbuf[2][84]; static int ddlen[2]={0,0};
static void gpsDetect(){ UART* cand[2]={&Serial1,&Serial2};
  for(int k=0;k<2;k++){ while(cand[k]->available()){ char ch=cand[k]->read();
    if(ch=='$'){ ddlen[k]=0; ddbuf[k][ddlen[k]++]=ch; }
    else if(ddlen[k]>0&&ddlen[k]<82){ if(ch=='\n'||ch=='\r'){ ddbuf[k][ddlen[k]]=0;
      if(ddlen[k]>6&&ddbuf[k][1]=='G'){ gpsPort=cand[k]; gpsPortIdx=k+1;
        snprintf(dev[DEV_GPS].iface,sizeof dev[DEV_GPS].iface,"Serial%d NMEA",gpsPortIdx);
        char m[22]; snprintf(m,sizeof m,"found on Serial%d",gpsPortIdx); tlog("GPS",m); return; }
      ddlen[k]=0; } else ddbuf[k][ddlen[k]++]=ch; } } }
}
static void gpsPoll(){ Device& d=dev[DEV_GPS];
  if(!gpsPort){ gpsDetect(); if(!gpsPort){ d.state=DS_WAIT; strcpy(d.l1,"detecting port..."); d.l2[0]=0; return; } }
  while(gpsPort->available()){ char c=gpsPort->read(); d.bytes++; d.lastRx=millis();
    if(c=='$'){ nmeaLen=0; nmea[nmeaLen++]=c; }
    else if(nmeaLen>0&&nmeaLen<(int)sizeof(nmea)-1){ if(c=='\n'||c=='\r'){ nmea[nmeaLen]=0; if(nmeaLen>6) gpsSentence(nmea); nmeaLen=0; } else nmea[nmeaLen++]=c; } }
  bool live=(millis()-d.lastRx)<3000&&d.bytes>0;
  d.state=!live?DS_WAIT:(gps.valid?DS_OK:DS_WARN);
  if(!live){ strcpy(d.l1,"no data"); d.l2[0]=0; }
  else if(gps.valid){ snprintf(d.l1,sizeof d.l1,"FIX %d sat %s",gps.sats,gps.utc); snprintf(d.l2,sizeof d.l2,"%.4f,%.4f",gps.lat,gps.lon); }
  else { snprintf(d.l1,sizeof d.l1,"searching %d sat",gps.sats); strcpy(d.l2,"no fix"); }
}

// -------- RADAR --------
#define RADAR_PIN 2
struct Radar { bool motion; uint32_t count, lastMotion; bool everSeen; } radar;
static void radarPoll(){ bool m=digitalRead(RADAR_PIN); static bool prev=false;
  if(m&&!prev){ radar.count++; radar.lastMotion=millis(); radar.everSeen=true; tlog("RADAR","motion"); }
  prev=m; radar.motion=m; Device& d=dev[DEV_RADAR];
  d.state=!radar.everSeen?DS_WAIT:(m?DS_OK:DS_WARN);
  if(!radar.everSeen){ strcpy(d.l1,"idle (no motion)"); d.l2[0]=0; }
  else { strcpy(d.l1,m?"MOTION detected":"clear"); snprintf(d.l2,sizeof d.l2,"%lu evt  %lus ago",(unsigned long)radar.count,(unsigned long)((millis()-radar.lastMotion)/1000)); }
}

// -------- NODE --------
struct Node { uint32_t bleCount; int lastRssi; uint32_t loraRx; char last[26]; } node;
char nline[80]; int nlen=0;
static void nodeLine(char* s){
  if(!strncmp(s,"BLE",3)){ node.bleCount++; char* sp=strchr(s+4,' '); if(sp) node.lastRssi=atoi(sp+1); snprintf(node.last,sizeof node.last,"%.25s",s); tlog("BLE",s+4); }
  else if(!strncmp(s,"LORA",4)){ node.loraRx++; tlog("LORA",s+5); }
  else if(!strncmp(s,"NODE",4)){ snprintf(node.last,sizeof node.last,"%.25s",s+5); }
  else if(*s){ tlog("NODE",s); }
}
static void nodePoll(){ while(Serial3.available()){ char c=Serial3.read(); dev[DEV_NODE].bytes++; dev[DEV_NODE].lastRx=millis();
    if(c=='\n'||c=='\r'){ if(nlen){ nline[nlen]=0; nodeLine(nline); nlen=0; } } else if(nlen<(int)sizeof(nline)-1) nline[nlen++]=c; }
  Device& d=dev[DEV_NODE]; bool live=(millis()-d.lastRx)<4000&&d.bytes>0; d.state=!live?DS_WAIT:DS_OK;
  if(!live){ strcpy(d.l1,"no data"); d.l2[0]=0; }
  else { snprintf(d.l1,sizeof d.l1,"BLE %lu  LoRa %lu",(unsigned long)node.bleCount,(unsigned long)node.loraRx); snprintf(d.l2,sizeof d.l2,"rssi %d dBm",node.lastRssi); }
}

// =========================================================================
//  MICROPHONE  (PDM, 16-bit / 16 kHz mono) + audio passthrough to the Pi
// =========================================================================
static const int MIC_RATE = 16000;
static const int RING = 8192;                 // ~0.5 s of audio
volatile int16_t ring[RING];
volatile uint32_t rHead = 0;                  // samples written by ISR
uint32_t rTail = 0;                           // samples drained by loop
short pdmBuf[512];
bool micOK = false, micStream = false;
uint32_t streamBytes = 0;
int vuPeak = 0, vuHold = 0; uint32_t vuHoldMs = 0;   // 0..32767
static const int WFN = 300;                   // waveform columns
uint8_t wf[WFN]; int wfHead = 0; int wfAccum = 0, wfCnt = 0;

static void onPDMdata(){
  int bytes = PDM.available();
  if (bytes > (int)sizeof(pdmBuf)) bytes = sizeof(pdmBuf);
  PDM.read(pdmBuf, bytes);
  int n = bytes / 2;
  for (int i = 0; i < n; i++){ ring[rHead % RING] = pdmBuf[i]; rHead++; }
}
static void micService(){
  if (!micOK) return;
  uint32_t head = rHead;                       // snapshot (ISR advances it)
  if (head - rTail > (uint32_t)RING) rTail = head - RING;   // overflow: drop oldest
  static int16_t out[1024];
  while (rTail != head){
    int n = 0;
    while (rTail != head && n < 1024){
      int16_t s = ring[rTail % RING]; rTail++; out[n++] = s;
      int a = s < 0 ? -s : s;
      if (a > vuPeak) vuPeak = a;
      if (a > wfAccum) wfAccum = a;
      if (++wfCnt >= MIC_RATE / 60){           // ~60 waveform cols per second
        wf[wfHead] = (uint8_t)(wfAccum >> 8);  // 0..127
        wfHead = (wfHead + 1) % WFN; wfAccum = 0; wfCnt = 0;
      }
    }
    if (micStream && n > 0){                    // non-blocking passthrough
      int can = Serial.availableForWrite();
      if (can >= n * 2){ Serial.write((uint8_t*)out, n * 2); streamBytes += n * 2; }
      // else drop this batch rather than stall the UI
    }
  }
}

// =========================================================================
//  UART SNIFFER  (passive, Serial4 = D15 RX) + optional passthrough to Pi
// =========================================================================
static const long SNIFF_BAUDS[] = {9600,19200,38400,57600,115200,230400,460800,921600,1500000};
static const int SNIFF_NB = 9;
int sniffBi = 4; long sniffBaud = 115200;        // default 115200
static const int SBUF = 4096;
uint8_t sbuf[SBUF]; uint32_t sbufN = 0;          // circular ring of recent bytes
uint32_t sniffTotal=0, sniffSec=0, sniffRate=0, sniffLastSec=0;
bool sniffStream = false;                        // mic owns USB too (mutually exclusive)
bool sniffText = false;                          // dump box: false = hex, true = text lines
static void sniffSetBaud(int idx){ sniffBi=(idx%SNIFF_NB+SNIFF_NB)%SNIFF_NB; sniffBaud=SNIFF_BAUDS[sniffBi];
  Serial4.end(); Serial4.begin(sniffBaud); char m[24]; snprintf(m,sizeof m,"baud %ld",sniffBaud); tlog("SNIF",m); }
uint32_t sTail = 0;                              // next ring byte to stream to the Pi
static void sniffStreamStart(){ sTail = sbufN - (sbufN < (uint32_t)SBUF ? sbufN : (uint32_t)SBUF); }   // include the ring backlog
static void sniffPoll(){
  while(Serial4.available()){ uint8_t c=Serial4.read(); sniffTotal++; sniffSec++;
    sbuf[sbufN % SBUF]=c; sbufN++; }
  // Drain the ring in 64-byte packets. (availableForWrite() isn't usable on the GIGA's USB CDC,
  // so gating on it dropped every byte.) The CDC write returns at once when no host has the port open.
  if(sniffStream){
    if(sbufN - sTail > (uint32_t)SBUF) sTail = sbufN - SBUF;   // fell a full ring behind: skip ahead
    uint8_t chunk[64];
    while(sTail != sbufN){ int n=0; while(n<64 && sTail!=sbufN) chunk[n++]=sbuf[(sTail++) % SBUF]; Serial.write(chunk,n); }
  } else sTail = sbufN;
  uint32_t now=millis(); if(now-sniffLastSec>=1000){ sniffRate=sniffSec; sniffSec=0; sniffLastSec=now; }
}

// =========================================================================
//  RADAR  (Road Scout node -> deckhub -> USB: "RADAR <band> <synthMHz> <rssi> <alert> <lock> <src> <class>")
// =========================================================================
struct RadarState { char band[10]; float synth; float rssi; int alert; int lock; char src[8]; char cls[10]; uint32_t lastMs; uint32_t alerts; uint32_t lastAlertMs; } rad;
char rxLine[100]; int rxLen=0;
static void parseRadar(char* s){
  if(strncmp(s,"RADAR ",6)) return;
  char band[10]={0},src[8]={0},cls[10]={0}; float synth=0,rssi=0; int al=0,lk=0;
  if(sscanf(s+6,"%9s %f %f %d %d %7s %9s",band,&synth,&rssi,&al,&lk,src,cls)>=5){
    if(al && !rad.alert){ rad.alerts++; rad.lastAlertMs=millis(); tlog("RDR",band); }
    strncpy(rad.band,band,9); rad.synth=synth; rad.rssi=rssi; rad.alert=al; rad.lock=lk;
    strncpy(rad.src,src,7); strncpy(rad.cls,cls,9); rad.lastMs=millis();
  }
}
static const char* radarFreq(const char* b){
  if(!strcmp(b,"X"))   return "10.525 GHz";
  if(!strcmp(b,"K"))   return "24.1 GHz";
  if(!strcmp(b,"Ka"))  return "33.4-36 GHz";
  if(!strcmp(b,"laser"))return "905 nm laser";
  return "";
}

// =========================================================================
//  touch  (GT911 native 480x800 -> GFX rotation 3 landscape 800x480)
// =========================================================================
static void tmap(int tx, int ty, int& dx, int& dy){
  dx = 799 - ty;          // display X from touch Y
  dy = tx;                // display Y from touch X
  if (dx < 0) dx = 0; if (dx > 799) dx = 799;
  if (dy < 0) dy = 0; if (dy > 479) dy = 479;
}
int lastTx = -1, lastTy = -1, lastDx = -1, lastDy = -1;   // for on-screen calibration dot

// =========================================================================
//  drawing helpers
// =========================================================================
static void txt(int x,int y,const char* s,uint16_t c,int sz=1){ gfx.setTextSize(sz); gfx.setTextColor(c); gfx.setCursor(x,y); gfx.print(s); }
static uint16_t stateColor(DevState s){ return s==DS_OK?C_OK:s==DS_WARN?C_WARN:s==DS_ERR?C_ERR:C_MUT; }
static const char* stateText(DevState s){ return s==DS_OK?"LIVE":s==DS_WARN?"WARN":s==DS_ERR?"ERR":"WAIT"; }

static void drawHeader(){
  gfx.fillRect(0,0,W,HDR,C_BAR); gfx.drawFastHLine(0,HDR,W,C_LINE);
  txt(8,9,"MAKER DECK PRO",C_CYAN,2);
  gfx.fillRect(430,6,W-436,HDR-10,C_BAR);
  char b[48]; uint32_t s=millis()/1000;
  int live=0; for(int i=0;i<3;i++) if(dev[i].state==DS_OK||dev[i].state==DS_WARN) live++;
  snprintf(b,sizeof b,"up %02lu:%02lu:%02lu  dev %d/3  %lu Hz",(unsigned long)(s/3600),(unsigned long)((s/60)%60),(unsigned long)(s%60),live,(unsigned long)loopHz);
  txt(440,13,b,C_FG);
}
static const char* TAB_NAME[T_COUNT]={"HOME","DEVICES","GPS","MIC","SNIFF","RADAR","LOG"};
static void drawTabBar(){
  int ty=H-TAB_H, tw=W/T_COUNT;
  for(int i=0;i<T_COUNT;i++){ int x=i*tw; bool on=(i==tab);
    gfx.fillRect(x,ty,tw-1,TAB_H,on?C_TABON:C_BAR);
    gfx.drawRect(x,ty,tw-1,TAB_H,C_LINE);
    if(on){ gfx.fillRect(x,ty,tw-1,3,C_CYAN); }
    uint16_t tc=on?C_CYAN:C_MUT;
    int len=strlen(TAB_NAME[i]); int cx=x+(tw-len*12)/2;
    txt(cx,ty+18,TAB_NAME[i],tc,2);
  }
}
static void clearContent(){ gfx.fillRect(0,CY,W,CH,C_BG); }

static void viewHome(){
  int x=20,y=CY+20; char b[48];
  txt(x,y,"DECK HUB",C_CYAN,2); y+=34;
  txt(x,y,"ROLE",C_MUT); txt(x+150,y,"hub / aggregator",C_FG,2); y+=28;
#if HUB_WIFI
  txt(x,y,"WIFI",C_MUT);
  if(apUp){ txt(x+150,y,AP_SSID,C_OK,2); y+=26; snprintf(b,sizeof b,"ip %s",hubIP); txt(x+150,y,b,C_MUT); y+=26; }
  else { txt(x+150,y,"off",C_MUT,2); y+=26; }
#endif
  snprintf(b,sizeof b,"%lu KB",(unsigned long)(freeHeap/1024)); txt(x,y,"FREE RAM",C_MUT); txt(x+150,y,b,C_FG,2); y+=28;
  snprintf(b,sizeof b,"%lu /s",(unsigned long)loopHz); txt(x,y,"LOOP RATE",C_MUT); txt(x+150,y,b,C_FG,2); y+=28;
  int live=0; uint32_t by=0; for(int i=0;i<3;i++){ if(dev[i].state==DS_OK||dev[i].state==DS_WARN) live++; by+=dev[i].bytes; }
  snprintf(b,sizeof b,"%d / 3 live",live); txt(x,y,"DEVICES",C_MUT); txt(x+150,y,b,C_FG,2); y+=28;
  snprintf(b,sizeof b,"%lu B",(unsigned long)by); txt(x,y,"RX TOTAL",C_MUT); txt(x+150,y,b,C_FG,2); y+=28;
  snprintf(b,sizeof b,"%s",micStream?"REC -> Pi":(micOK?"ready":"--")); txt(x,y,"MIC",C_MUT); txt(x+150,y,b,micStream?C_ERR:C_MUT,2);
  // right column: device pills
  int rx=470,ry=CY+70; const uint16_t ac[3]={C_OK,C_WARN,C_VIO};
  for(int i=0;i<3;i++){ Device& d=dev[i]; txt(rx,ry,d.name,ac[i],2);
    uint16_t sc=stateColor(d.state); gfx.fillRect(rx+200,ry-2,54,18,sc); txt(rx+206,ry+2,stateText(d.state),C_BG); ry+=26;
    txt(rx+10,ry,d.l1,C_FG); ry+=22; }
}
static void viewDevices(){
  int y=CY+16; const uint16_t ac[3]={C_OK,C_WARN,C_VIO};
  for(int i=0;i<3;i++){ Device& d=dev[i]; int x=20;
    gfx.fillRect(x,y,W-40,116,C_PANEL); gfx.drawRect(x,y,W-40,116,C_LINE); gfx.fillRect(x,y,4,116,ac[i]);
    txt(x+16,y+12,d.name,ac[i],2);
    uint16_t sc=stateColor(d.state); gfx.fillRect(x+W-40-74,y+10,60,20,sc); txt(x+W-40-68,y+14,stateText(d.state),C_BG);
    txt(x+16,y+44,d.iface,C_MUT);
    txt(x+16,y+66,d.l1,C_FG,2); if(d.l2[0]) txt(x+16,y+92,d.l2,C_MUT);
    y+=124; }
}
static void viewGPS(){
  int x=24,y=CY+18; char b[48]; Device& d=dev[DEV_GPS];
  uint16_t sc=stateColor(d.state);
  txt(x,y,"GPS",C_CYAN,3); gfx.fillRect(x+120,y+2,80,24,sc); txt(x+128,y+6,stateText(d.state),C_BG,2); y+=44;
  txt(x,y,d.iface,C_MUT); y+=26;
  if(gps.valid){
    snprintf(b,sizeof b,"%.6f",gps.lat); txt(x,y,"LAT",C_MUT); txt(x+120,y,b,C_OK,3); y+=38;
    snprintf(b,sizeof b,"%.6f",gps.lon); txt(x,y,"LON",C_MUT); txt(x+120,y,b,C_OK,3); y+=38;
    snprintf(b,sizeof b,"%.0f m",gps.altM); txt(x,y,"ALT",C_MUT); txt(x+120,y,b,C_FG,2); y+=28;
    snprintf(b,sizeof b,"%.1f kn",gps.speedKn); txt(x,y,"SPEED",C_MUT); txt(x+120,y,b,C_FG,2); y+=28;
  } else {
    txt(x,y,"NO FIX",C_WARN,3); y+=40;
    txt(x,y,"acquiring satellites...",C_MUT); y+=28;
  }
  snprintf(b,sizeof b,"%d",gps.sats); txt(x,y,"SATS",C_MUT); txt(x+120,y,b,C_FG,2);
  snprintf(b,sizeof b,"UTC %s",gps.utc); txt(x+300,y,b,C_MUT);
  // sat bar graphic
  int bx=470,by=CY+40; txt(bx,by,"SATELLITES USED",C_MUT); by+=20;
  for(int i=0;i<12;i++){ int on=i<gps.sats; gfx.fillRect(bx+i*22,by+ (on?0:20),16,on?44:24, on?C_OK:C_PANEL); }
}
static void drawMicButton(){
  int bx=560,by=CY+20,bw=210,bh=70;
  gfx.fillRect(bx,by,bw,bh,micStream?C_ERR:C_PANEL); gfx.drawRect(bx,by,bw,bh,micStream?C_ERR:C_LINE);
  if(micStream){ gfx.fillCircle(bx+28,by+35,12,C_BG); txt(bx+50,by+26,"REC -> Pi",C_BG,2); }
  else { gfx.fillCircle(bx+28,by+35,12,C_ERR); txt(bx+50,by+26,"REC -> Pi",C_FG,2); }
}
static void viewMicStatic(){
  txt(24,CY+14,"MICROPHONE",C_MAG,2);
  txt(24,CY+40,micOK?"PDM 16-bit  16 kHz mono":"PDM init FAILED",micOK?C_MUT:C_ERR);
  drawMicButton();
}
static void viewMicDyn(){
  char b[40];
  // VU meter
  int mx=24,my=CY+70,mw=500,mh=40;
  gfx.fillRect(mx,my,mw,mh,C_PANEL); gfx.drawRect(mx,my,mw,mh,C_LINE);
  int lvl=(vuPeak*mw)/32767; if(lvl>mw) lvl=mw;
  uint16_t lc = lvl>mw*3/4?C_ERR:(lvl>mw/2?C_WARN:C_OK);
  gfx.fillRect(mx+1,my+1,lvl>2?lvl-2:0,mh-2,lc);
  if(vuPeak>vuHold||millis()-vuHoldMs>400){ vuHold=vuPeak; vuHoldMs=millis(); }
  int hx=mx+(vuHold*mw)/32767; if(hx>mx+mw-2) hx=mx+mw-2; gfx.drawFastVLine(hx,my,mh,C_FG);
  txt(mx,my-14,"LEVEL",C_MUT);
  snprintf(b,sizeof b,"%d%%",(vuPeak*100)/32767); txt(mx+mw+12,my+14,b,C_FG,2);
  vuPeak=0;
  // waveform scope
  int wx=24,wy=CY+150,ww=WFN,wh=120, mid=wy+wh/2;
  gfx.fillRect(wx,wy,ww,wh,C_BG); gfx.drawRect(wx,wy,ww,wh,C_LINE); gfx.drawFastHLine(wx,mid,ww,C_PANEL);
  for(int i=0;i<WFN;i++){ int idx=(wfHead+i)%WFN; int a=wf[idx]; int h=(a*wh)/128; if(h>wh) h=wh;
    gfx.drawFastVLine(wx+i,mid-h/2,h,C_CYAN); }
  // stream stats
  int sx=560,sy=CY+110;
  if(micStream){ txt(sx,sy,"STREAMING",C_ERR,2); sy+=26; snprintf(b,sizeof b,"%lu KB sent",(unsigned long)(streamBytes/1024)); txt(sx,sy,b,C_FG); sy+=18; txt(sx,sy,"-> deckhub WAV",C_MUT); }
  else { txt(sx,sy,"tap REC to send",C_MUT); sy+=20; txt(sx,sy,"mic audio to Pi",C_MUT); }
}
static void drawSniffButtons(){
  int bx=556,by=CY+14,bw=104,bh=42;
  gfx.fillRect(bx,by,bw,bh,C_PANEL); gfx.drawRect(bx,by,bw,bh,C_LINE);
  txt(bx+10,by+6,"BAUD",C_CYAN); char b[16]; snprintf(b,sizeof b,"%ld",sniffBaud); txt(bx+10,by+22,b,C_FG);
  int px=668,py=CY+14,pw=120,ph=42;
  gfx.fillRect(px,py,pw,ph,sniffStream?C_ERR:C_PANEL); gfx.drawRect(px,py,pw,ph,sniffStream?C_ERR:C_LINE);
  if(sniffStream) txt(px+8,py+14,"STREAMING",C_BG,2); else txt(px+30,py+14,"-> Pi",C_FG,2);
}
// =========================================================================
//  PIN ID  (find the TX pin + baud on an unknown header, receive-only)
//  Three probe wires are watched at the same time while the target boots:
//    A = D15 (also the Serial4 RX decoder)   B = D22   C = D24
//  Target GND -> GIGA GND. Never wire D14: it is Serial4 TX and the GIGA drives it.
//  Per probe: edge count and the shortest stable pulse (one bit -> baud) over
//  the boot window, then the idle level with and without the GIGA's ~40k
//  pull-down (a stiff rail or idle TX holds HIGH; a weak pull-up on an RX
//  input usually drops). Bit timing uses the DWT cycle counter with IRQs off
//  in short chunks, so ISR latency can't shorten a pulse and fake a high baud.
// =========================================================================
#define NPROBE 3
static const pin_size_t PROBE_PIN[NPROBE] = {15, 22, 24};
static const char PROBE_TAG[NPROBE] = {'A','B','C'};
enum PVerdict { PV_NONE, PV_TX, PV_RAIL, PV_PULLUP, PV_LOW, PV_FLOAT };
static const char* const PV_TEXT[] = {"--","TX","RAIL","PULL-UP","LOW","FLOAT"};
static uint16_t pvCol(int v){ return v==PV_TX?C_OK:v==PV_RAIL?C_FG:v==PV_PULLUP?C_WARN:v==PV_FLOAT?C_ERR:C_MUT; }
#define PKS 24                                   // smallest pulses kept per probe
#define PNOISE 250                               // cycles; shorter = ringing (>1.9 Mbaud)
#define PID_MIN_EDGES 100
static const uint32_t PID_WINDOW_MS = 25000;
struct Probe { uint32_t edges, small[PKS], bitCyc, baud; uint8_t idlePct, pdPct, verdict; };
Probe probe[NPROBE];
int pidTx = -1; bool pidRan = false, pidScanning = false;
char pidMsg[100] = "target ON, tap SCAN, then power-cycle the target"; uint16_t pidMsgCol = C_MUT;
#define PID_Y (CY+240)

static void dwtOn(){ CoreDebug->DEMCR|=CoreDebug_DEMCR_TRCENA_Msk; DWT->LAR=0xC5ACCE55; DWT->CYCCNT=0; DWT->CTRL|=DWT_CTRL_CYCCNTENA_Msk; }
static int nearestSniffIdx(uint32_t baud){ int best=0; float be=1e30f;
  for(int i=0;i<SNIFF_NB;i++){ float e=fabsf((float)baud-(float)SNIFF_BAUDS[i])/(float)SNIFF_BAUDS[i]; if(e<be){ be=e; best=i; } }
  return best; }
static void pidSetMsg(uint16_t col,const char* fmt,...){ va_list ap; va_start(ap,fmt); vsnprintf(pidMsg,sizeof pidMsg,fmt,ap); va_end(ap); pidMsgCol=col; }

static void drawPinId(){
  char b[80];
  gfx.fillRect(16,PID_Y-4,W-32,CY+CH-(PID_Y-4),C_BG);
  txt(24,PID_Y+2,"PIN ID",C_MAG,2);
  txt(24,PID_Y+24,"probes A=D15 B=D22 C=D24   target GND -> GIGA GND   never wire D14",C_MUT);
  int bx=556,by=PID_Y-2;
  gfx.fillRect(bx,by,104,42,pidScanning?C_ERR:C_PANEL); gfx.drawRect(bx,by,104,42,pidScanning?C_ERR:C_LINE);
  txt(bx+16,by+14,pidScanning?"STOP":"SCAN",pidScanning?C_BG:C_FG,2);
  gfx.fillRect(668,by,120,42,C_PANEL); gfx.drawRect(668,by,120,42,C_LINE);
  txt(678,by+6,"VIEW",C_CYAN); txt(678,by+20,sniffText?"TEXT":"HEX",C_FG,2);
  for(int i=0;i<NPROBE;i++){ Probe& p=probe[i]; int y=PID_Y+46+i*22;
    snprintf(b,sizeof b,"%c D%d",PROBE_TAG[i],(int)PROBE_PIN[i]); txt(24,y,b,C_CYAN,2);
    if(pidScanning){ txt(120,y,"watch",C_MUT,2); snprintf(b,sizeof b,"edges %lu",(unsigned long)p.edges); txt(380,y+4,b,p.edges?C_OK:C_MUT); continue; }
    if(!pidRan){ txt(120,y,"--",C_MUT,2); continue; }
    txt(120,y,PV_TEXT[p.verdict],pvCol(p.verdict),2);
    if(p.verdict==PV_TX){ snprintf(b,sizeof b,"%lu",(unsigned long)SNIFF_BAUDS[nearestSniffIdx(p.baud)]); txt(230,y,b,C_OK,2); }
    if(p.bitCyc) snprintf(b,sizeof b,"edges %lu  idle %u%%  pd %u%%  bit %lucyc ~%lu",(unsigned long)p.edges,p.idlePct,p.pdPct,(unsigned long)p.bitCyc,(unsigned long)p.baud);
    else         snprintf(b,sizeof b,"edges %lu  idle %u%%  pd %u%%",(unsigned long)p.edges,p.idlePct,p.pdPct);
    txt(380,y+4,b,C_MUT);
  }
  txt(24,PID_Y+116,pidMsg,pidMsgCol);
}

static void pidScan(uint32_t winMs=PID_WINDOW_MS){
  Serial4.end();                                 // free D15 for raw GPIO reads
  GPIO_TypeDef* port[NPROBE]; uint32_t mask[NPROBE], prev[NPROBE], last[NPROBE]; bool seen[NPROBE];
  for(int i=0;i<NPROBE;i++){
    pinMode(PROBE_PIN[i],INPUT);
    PinName pn=digitalPinToPinName(PROBE_PIN[i]);
    port[i]=(GPIO_TypeDef*)(GPIOA_BASE+0x400UL*STM_PORT(pn)); mask[i]=1UL<<STM_PIN(pn);
    Probe& p=probe[i]; p.edges=0; p.bitCyc=0; p.baud=0; p.idlePct=0; p.pdPct=0; p.verdict=PV_NONE;
    for(int k=0;k<PKS;k++) p.small[k]=0xFFFFFFFF;
    prev[i]=port[i]->IDR&mask[i]; seen[i]=false; last[i]=0;
  }
  dwtOn();
  pidTx=-1; pidRan=false; pidScanning=true;
  pidSetMsg(C_WARN,"POWER-CYCLE THE TARGET NOW  (%lu s window, tap STOP to end early)",(unsigned long)(winMs/1000));
  drawPinId(); tlog("PID","scan armed");

  // ---- boot window: count edges, keep the shortest pulses per probe ----
  const uint32_t chunk=SystemCoreClock/20;       // 50 ms with IRQs off, then a 2 ms breather
  uint32_t t0=millis(), lastUi=0; bool released=false, stop=false;
  while(!stop && millis()-t0<winMs){
    __disable_irq();
    uint32_t c0=DWT->CYCCNT;
    while(DWT->CYCCNT-c0<chunk){
      uint32_t now=DWT->CYCCNT;
      for(int i=0;i<NPROBE;i++){
        uint32_t v=port[i]->IDR&mask[i]; if(v==prev[i]) continue;
        prev[i]=v; Probe& p=probe[i]; p.edges++;
        if(seen[i]){ uint32_t g=now-last[i];
          if(g>=PNOISE && g<p.small[PKS-1]){ int k=PKS-1; while(k>0&&p.small[k-1]>g){ p.small[k]=p.small[k-1]; k--; } p.small[k]=g; } }
        seen[i]=true; last[i]=now;
      }
    }
    __enable_irq();
    delay(2);                                    // let USB / WiFi / PDM catch up
    for(int i=0;i<NPROBE;i++){ seen[i]=false; prev[i]=port[i]->IDR&mask[i]; }   // no gaps across the breather
    uint32_t el=millis()-t0;
    if(el-lastUi>=1000){ lastUi=el;
      pidSetMsg(C_WARN,"POWER-CYCLE THE TARGET NOW  %lu s left  (tap STOP to end early)",(unsigned long)((winMs-el+999)/1000));
      drawPinId();
      GDTpoint_t pts[5]; uint8_t n=touch.getTouchPoints(pts);
      if(n==0) released=true; else if(released) stop=true;   // a fresh tap ends the window
    }
  }
  { GDTpoint_t pts[5]; uint32_t w=millis(); while(touch.getTouchPoints(pts)>0 && millis()-w<2000) delay(20); }

  // ---- idle level: plain input, then with the GIGA's pull-down ----
  uint32_t hi[NPROBE]={0}, pdh[NPROBE]={0}, ns=0, nd=0;
  uint32_t ts=millis(); while(millis()-ts<200){ for(int i=0;i<NPROBE;i++) if(port[i]->IDR&mask[i]) hi[i]++; ns++; }
  for(int i=0;i<NPROBE;i++) pinMode(PROBE_PIN[i],INPUT_PULLDOWN);
  delay(20);
  ts=millis(); while(millis()-ts<100){ for(int i=0;i<NPROBE;i++) if(port[i]->IDR&mask[i]) pdh[i]++; nd++; }
  for(int i=0;i<NPROBE;i++) pinMode(PROBE_PIN[i],INPUT);

  // ---- verdicts ----
  for(int i=0;i<NPROBE;i++){ Probe& p=probe[i];
    p.idlePct=ns?(uint8_t)(hi[i]*100/ns):0; p.pdPct=nd?(uint8_t)(pdh[i]*100/nd):0;
    if(p.small[2]!=0xFFFFFFFF){                  // 1-bit cluster: 3rd smallest up to +30%, averaged
      uint32_t s=p.small[2], lim=s+s*3/10; uint64_t sum=0; uint32_t cnt=0;
      for(int k=2;k<PKS&&p.small[k]<=lim;k++){ sum+=p.small[k]; cnt++; }
      if(cnt>=8){ p.bitCyc=(uint32_t)(sum/cnt); p.baud=(uint32_t)((uint64_t)SystemCoreClock/p.bitCyc); }   // 8+ agreeing pulses, else noise
    }
    if(p.edges>=PID_MIN_EDGES&&p.bitCyc)  p.verdict=PV_TX;
    else if(p.idlePct>=95)                p.verdict=(p.pdPct>=90)?PV_RAIL:PV_PULLUP;
    else if(p.idlePct<=5)                 p.verdict=PV_LOW;
    else                                  p.verdict=PV_FLOAT;
    if(p.verdict==PV_TX&&(pidTx<0||p.edges>probe[pidTx].edges)) pidTx=i;
  }
  pidScanning=false; pidRan=true;

  if(pidTx>=0){ Probe& t=probe[pidTx];
    sniffBi=nearestSniffIdx(t.baud); sniffBaud=SNIFF_BAUDS[sniffBi];
    char m[40]; snprintf(m,sizeof m,"TX=%c D%d %ld",PROBE_TAG[pidTx],(int)PROBE_PIN[pidTx],sniffBaud); tlog("PID",m);
    if(pidTx==0) pidSetMsg(C_OK,"TX on probe A (D15) @ %ld 8N1 -- decoding. Power-cycle again to read the boot log.",sniffBaud);
    else         pidSetMsg(C_OK,"TX on probe %c (D%d) @ %ld -- move that wire to D15, then power-cycle to decode.",PROBE_TAG[pidTx],(int)PROBE_PIN[pidTx],sniffBaud);
  } else {
    tlog("PID","no TX found");
    pidSetMsg(C_ERR,"No UART traffic seen. Check GND, wires, and power-cycle inside the window.");
  }
  sbufN=0; sniffTotal=0;
  Serial4.begin(sniffBaud);
}

// USB report for a remote run ("PINS" quick look / "PINID" boot window), one line per probe
static void pidReport(){
  char b[160];
  for(int i=0;i<NPROBE;i++){ Probe& p=probe[i];
    snprintf(b,sizeof b,"PID %c D%d %s edges=%lu idle=%u%% pd=%u%% bit=%lucyc baud~%lu std=%ld\n",PROBE_TAG[i],(int)PROBE_PIN[i],PV_TEXT[p.verdict],
      (unsigned long)p.edges,p.idlePct,p.pdPct,(unsigned long)p.bitCyc,(unsigned long)p.baud,p.verdict==PV_TX?SNIFF_BAUDS[nearestSniffIdx(p.baud)]:0L);
    Serial.write((const uint8_t*)b,strlen(b)); }
  snprintf(b,sizeof b,"PID END %s\n",pidMsg); Serial.write((const uint8_t*)b,strlen(b));
}
static void viewSniff(bool full);
static void pidRemote(uint32_t winMs){
  sniffStream=false; micStream=false; tab=T_SNIFF; drawTabBar(); clearContent(); viewSniff(true);
  pidScan(winMs); pidReport(); tabChanged=true;
}

static void drawSniffText(int hx,int hy,int rows){
  const int COLS=123; static char ln[12][COLS+1]; static char cur[COLS+1];
  if(rows>12) rows=12;
  uint32_t avail=sbufN<(uint32_t)SBUF?sbufN:(uint32_t)SBUF; uint32_t take=avail<1600?avail:1600;
  int head=0,count=0,cl=0;
  auto push=[&](){ cur[cl]=0; memcpy(ln[head],cur,cl+1); head=(head+1)%rows; if(count<rows) count++; cl=0; };
  for(uint32_t k=sbufN-take;k<sbufN;k++){ uint8_t v=sbuf[k%SBUF];
    if(v=='\n'){ push(); continue; } if(v=='\r') continue;
    cur[cl++]=(v>=32&&v<127)?(char)v:(v=='\t'?' ':'.'); if(cl>=COLS) push(); }
  if(cl) push();
  gfx.setTextSize(1); gfx.setTextColor(C_FG);
  for(int r=0;r<count;r++){ gfx.setCursor(hx+6,hy+4+r*14); gfx.print(ln[(head-count+r+rows)%rows]); }
}

static void viewSniff(bool full){
  char b[56];
  txt(24,CY+14,"UART SNIFFER",C_MAG,2);
  gfx.fillRect(24,CY+36,520,34,C_BG);     // clear the two live lines to avoid stale digits
  snprintf(b,sizeof b,"Serial4  D15 RX  @ %ld 8N1",sniffBaud); txt(24,CY+40,b,C_MUT);
  snprintf(b,sizeof b,"%lu bytes   %lu B/s",(unsigned long)sniffTotal,(unsigned long)sniffRate); txt(24,CY+56,b,sniffRate?C_OK:C_MUT);
  drawSniffButtons();
  if(full) drawPinId();
  int hx=24, hy=CY+78, rows=10;
  gfx.fillRect(hx,hy,752,rows*14+6,C_BG); gfx.drawRect(hx,hy,752,rows*14+6,C_LINE);
  if(sniffText){ drawSniffText(hx,hy,rows); txt(24,hy+rows*14+12,"tap BAUD to cycle rate   -> Pi streams raw capture to deckhub",C_MUT); return; }
  uint32_t show = sbufN < (uint32_t)(rows*16) ? sbufN : (uint32_t)(rows*16);
  uint32_t start = sbufN - show;
  gfx.setTextSize(1);
  for(int r=0;r<rows;r++){
    int y=hy+4+r*14; char line[80]; int o=0; char asc[17]; int ac=0;
    o+=snprintf(line+o,sizeof line-o,"%04X ",(unsigned)(start+r*16));
    for(int c=0;c<16;c++){ uint32_t k=(uint32_t)(r*16+c);
      if(k<show){ uint8_t v=sbuf[(start+k)%SBUF]; o+=snprintf(line+o,sizeof line-o,"%02X ",v); asc[ac++]=(v>=32&&v<127)?(char)v:'.'; }
      else { o+=snprintf(line+o,sizeof line-o,"   "); asc[ac++]=' '; } }
    asc[ac]=0;
    gfx.setTextColor(C_MUT); gfx.setCursor(hx+6,y); gfx.print(line);
    gfx.setTextColor(C_CYAN); gfx.setCursor(hx+6+332,y); gfx.print(asc);
  }
  txt(24,hy+rows*14+12,"tap BAUD to cycle rate   -> Pi streams raw capture to deckhub",C_MUT);
}
static void viewRadar(){
  bool fresh = rad.lastMs && (millis()-rad.lastMs < 3000);
  // status banner
  int bx=20,by=CY+12,bw=W-40,bh=66;
  uint16_t bc = !fresh ? C_PANEL : (rad.alert ? C_ERR : C_OK);
  gfx.fillRect(bx,by,bw,bh,bc); gfx.drawRect(bx,by,bw,bh,C_LINE);
  if(!fresh) txt(bx+16,by+24,"NO DATA FROM RADAR NODE",C_MUT,2);
  else if(rad.alert){ txt(bx+16,by+8,"! ALERT !",C_BG,3); txt(bx+200,by+16,rad.cls,C_BG,2); txt(bx+200,by+40,rad.src,C_BG); }
  else txt(bx+16,by+22,"CLEAR",C_BG,3);
  // band + frequency
  int y=CY+94; char b[40];
  gfx.fillRect(20,y-6,W-40,70,C_BG);   // clear dynamic area
  txt(20,y,"BAND",C_MUT); txt(110,y-8,fresh?rad.band:"--",C_CYAN,3); y+=42;
  const char* fq = radarFreq(rad.band);
  if(fresh && fq[0]) txt(110,y,fq,C_FG,2);
  else { snprintf(b,sizeof b,"synth %.0f MHz (uncal)",rad.synth); txt(110,y,fresh?b:"",C_MUT); }
  // RSSI bar
  int sy=CY+176; txt(20,sy,"SIGNAL",C_MUT);
  int barx=110,bary=sy-4,barw=420,barh=22;
  gfx.fillRect(barx,bary,barw,barh,C_PANEL); gfx.drawRect(barx,bary,barw,barh,C_LINE);
  int lv=(int)(rad.rssi/2.0f*barw); if(lv>barw)lv=barw; if(lv<0)lv=0;
  gfx.fillRect(barx+1,bary+1,lv>2?lv-2:0,barh-2, rad.alert?C_ERR:(rad.rssi>1.4?C_WARN:C_OK));
  snprintf(b,sizeof b,"%.2f V",rad.rssi); txt(barx+barw+12,sy,b,C_FG);
  // lock + counters
  int ly=CY+214; gfx.fillRect(20,ly-2,W-40,40,C_BG);
  snprintf(b,sizeof b,"LO %s    src %s    alerts %lu",rad.lock?"LOCK":"----",fresh?rad.src:"-",(unsigned long)rad.alerts); txt(20,ly,b,C_MUT); ly+=18;
  if(rad.lastAlertMs){ snprintf(b,sizeof b,"last alert %lus ago",(unsigned long)((millis()-rad.lastAlertMs)/1000)); txt(20,ly,b,C_MUT); }
  txt(560,CY+12,"Road Scout",C_VIO); txt(560,CY+28,"MAX2870 node",C_MUT);
}
static void viewLog(){
  int x=16,y=CY+14; gfx.setTextSize(1);
  for(int i=0;i<TLINES;i++){ int idx=(termHead+i)%TLINES; if(term[idx][0]){ gfx.setTextColor(C_FG); gfx.setCursor(x,y); gfx.print(term[idx]); } y+=14; }
  txt(W-150,CY+2,"tap to clear",C_MUT);
}

static void drawTab(bool full){
  if(full){ clearContent(); }
  switch(tab){
    case T_HOME: viewHome(); break;
    case T_DEV:  viewDevices(); break;
    case T_GPS:  viewGPS(); break;
    case T_MIC:  if(full) viewMicStatic(); viewMicDyn(); break;
    case T_SNIFF: viewSniff(full); break;
    case T_RADAR: viewRadar(); break;
    case T_LOG:  if(full||termDirty){ clearContent(); viewLog(); termDirty=false; } break;
  }
}

// =========================================================================
static void startWiFi(){
#if HUB_WIFI
  WiFi.config(IPAddress(192,168,4,1));
  int st=WiFi.beginAP(AP_SSID,AP_PASS);
  if(st==WL_AP_LISTENING||st==WL_CONNECTED){ apUp=true; IPAddress ip=WiFi.localIP(); snprintf(hubIP,sizeof hubIP,"%d.%d.%d.%d",ip[0],ip[1],ip[2],ip[3]); tlog("HUB","wifi AP up"); }
  else tlog("HUB","wifi AP failed");
#endif
}

void setup(){
  Serial.begin(115200);
  gfx.begin(); gfx.setRotation(3); gfx.fillScreen(C_BG);
  touch.begin();
  Serial1.begin(9600); Serial2.begin(9600); Serial3.begin(115200);
  Serial4.begin(sniffBaud);                 // UART sniffer (D15 RX, passive)
  pinMode(RADAR_PIN, INPUT_PULLDOWN);
  initDev(DEV_GPS,"GPS","auto S1/S2"); initDev(DEV_RADAR,"RADAR","D2 digital"); initDev(DEV_NODE,"NODE","Serial3 115k");
  memset(&gps,0,sizeof gps); for(int i=0;i<TLINES;i++) term[i][0]=0; for(int i=0;i<WFN;i++) wf[i]=0;

  PDM.setBufferSize(512);
  // PDM.setGain(40);
  micOK = PDM.begin(1, MIC_RATE);
  if(micOK){ PDM.onReceive(onPDMdata); tlog("MIC","PDM 16kHz ready"); } else tlog("MIC","PDM init failed");

  drawHeader(); drawTabBar();
  tlog("SYS","maker deck pro online");
  startWiFi();
  lastHzMs=millis(); tabChanged=true;
}

uint32_t lastDraw=0, lastHdr=0;
void loop(){
  gpsPoll(); radarPoll(); nodePoll(); micService(); sniffPoll(); loopCnt++;
  while(Serial.available()){ char c=Serial.read();     // RADAR lines from deckhub
    if(c=='\n'||c=='\r'){ if(rxLen>0){ rxLine[rxLen]=0;
        if(!strcmp(rxLine,"PINS")) pidRemote(5000); else if(!strcmp(rxLine,"PINID")) pidRemote(PID_WINDOW_MS);
        else if(!strcmp(rxLine,"SNIFSTAT")){ char m[80]; snprintf(m,sizeof m,"SNIF baud=%ld total=%lu rate=%lu stream=%d\n",sniffBaud,(unsigned long)sniffTotal,(unsigned long)sniffRate,(int)sniffStream); Serial.write((const uint8_t*)m,strlen(m)); }
        else if(!strcmp(rxLine,"SNIFON")){ micStream=false; sniffStream=true; Serial.write((const uint8_t*)"SNIFRAW\n",8); sniffStreamStart(); tlog("SNIF","stream -> Pi ON (usb)"); tabChanged=true; }
        else if(!strcmp(rxLine,"SNIFOFF")){ sniffStream=false; tlog("SNIF","stream OFF (usb)"); tabChanged=true; }
        else parseRadar(rxLine);
        rxLen=0; } }
    else if(rxLen<99) rxLine[rxLen++]=c; }
  uint32_t now=millis();
  if(now-lastHzMs>=1000){ loopHz=loopCnt; loopCnt=0; lastHzMs=now; freeHeap=mbedFreeHeap(); }

  // ---- touch ----
  GDTpoint_t pts[5]; uint8_t n=touch.getTouchPoints(pts);
  static uint32_t lastTap=0;
  if(n>0 && now-lastTap>250){ lastTap=now;
    int dx,dy; tmap(pts[0].x,pts[0].y,dx,dy);
    lastTx=pts[0].x; lastTy=pts[0].y; lastDx=dx; lastDy=dy;
    if(dy>=H-TAB_H){                       // tab bar
      int sel=dx/(W/T_COUNT); if(sel>=0&&sel<T_COUNT&&sel!=tab){ tab=sel; tabChanged=true; }
    } else if(tab==T_MIC){                 // REC button area
      if(dx>=560&&dx<=770&&dy>=CY+20&&dy<=CY+90){ micStream=!micStream;
        if(micStream){ sniffStream=false; streamBytes=0; Serial.write((const uint8_t*)"WAVE16K\n",8); tlog("MIC","stream -> Pi ON"); } else tlog("MIC","stream OFF"); drawMicButton(); }
    } else if(tab==T_SNIFF){               // BAUD + ->Pi buttons
      if(dx>=556&&dx<=660&&dy>=CY+14&&dy<=CY+56){ sniffSetBaud(sniffBi+1); tabChanged=true; }
      else if(dx>=556&&dx<=660&&dy>=PID_Y-2&&dy<=PID_Y+40){ sniffStream=false; pidScan(); lastTap=millis(); tabChanged=true; }
      else if(dx>=668&&dx<=788&&dy>=PID_Y-2&&dy<=PID_Y+40){ sniffText=!sniffText; tabChanged=true; }
      else if(dx>=668&&dx<=788&&dy>=CY+14&&dy<=CY+56){ sniffStream=!sniffStream;
        if(sniffStream){ micStream=false; Serial.write((const uint8_t*)"SNIFRAW\n",8); sniffStreamStart(); tlog("SNIF","stream -> Pi ON"); } else tlog("SNIF","stream OFF"); tabChanged=true; }
    } else if(tab==T_LOG){                 // tap clears log
      for(int i=0;i<TLINES;i++) term[i][0]=0; termHead=0; tlog("SYS","log cleared"); tabChanged=true;
    }
  }

  // ---- draw ----
  if(now-lastHdr>=500){ lastHdr=now; drawHeader(); }
  if(tabChanged){ drawTabBar(); drawTab(true); tabChanged=false; lastDraw=now; }
  else if(now-lastDraw>=120){ lastDraw=now; drawTab(false); }
}
