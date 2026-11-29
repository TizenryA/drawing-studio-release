# Keep WebView JavascriptInterface methods intact under R8
-keepclassmembers class * {
    @android.webkit.JavascriptInterface <methods>;
}

# Keep Chaquopy runtime bindings intact
-keep class com.chaquo.python.** { *; }
-dontwarn com.chaquo.python.**
