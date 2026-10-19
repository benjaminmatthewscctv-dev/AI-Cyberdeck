# Keep rules for the release build (Flutter's Gradle plugin shrinks release builds with R8).
# WorkManager stores its jobs in a Room database whose generated class is created by reflection; R8 removed its
# constructor and 0.2.0 build 2 crashed on launch ("NoSuchMethodException: androidx.work.impl.WorkDatabase_Impl.<init>").
-keep class androidx.work.impl.WorkDatabase_Impl { <init>(...); }
-keep class * extends androidx.room.RoomDatabase { <init>(...); }
-keep class androidx.work.** { *; }
-keep class * extends androidx.work.ListenableWorker { <init>(...); }
# Guardian's own native side is reached from Flutter method channels and the manifest
-keep class com.guardian.securitycenter.** { *; }
# Part 6 — Home protection when away: the official WireGuard tunnel library (com.wireguard.android:tunnel, GoBackend).
# libwg-go.so binds its JNI functions BY NAME (Java_com_wireguard_android_backend_GoBackend_wgTurnOn, wgTurnOff,
# wgGetSocketV4/V6, wgGetConfig, wgVersion): GoBackend's class name and its native methods must never be renamed or removed.
# GoBackend$VpnService is created by Android from the manifest (VpnService intent + BIND_VPN_SERVICE) and through
# Always-on VPN; Statistics$PeerStats is a record the library builds from the native config dump. The library is small,
# so all of it is kept as is rather than guessing which part the native side or the system reaches.
-keep class com.wireguard.** { *; }
-keep class * extends android.net.VpnService { <init>(); *; }
-keepclasseswithmembernames,includedescriptorclasses class com.wireguard.** { native <methods>; }
-keep interface com.wireguard.android.backend.GoBackend$AlwaysOnCallback { *; }
-keepattributes InnerClasses,EnclosingMethod,Signature
-dontwarn com.wireguard.**
