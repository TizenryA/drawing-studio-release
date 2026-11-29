# Keep WebView JavascriptInterface methods intact under R8
-keepclassmembers class * {
    @android.webkit.JavascriptInterface <methods>;
}
