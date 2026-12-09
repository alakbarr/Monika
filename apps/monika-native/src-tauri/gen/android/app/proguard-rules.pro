# Keep Tauri v2 Monika native Android plugin and @InvokeArg reflection classes intact under R8
-keep class ai.monika.trading.MainActivity { *; }
-keep class ai.monika.trading.MonikaAndroidPlugin { *; }
-keep class ai.monika.trading.KeystoreKeyArgs { *; }
-keep class ai.monika.trading.KeystoreSetArgs { *; }
-keep class ai.monika.trading.ShareFileArgs { *; }
-keep @app.tauri.annotation.TauriPlugin class * { *; }
-keep @app.tauri.annotation.InvokeArg class * { *; }
-keepclassmembers class * {
    @app.tauri.annotation.Command <methods>;
}
