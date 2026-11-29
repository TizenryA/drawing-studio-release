package com.tizenry.drawingstudio;

import android.app.Activity;
import android.app.AlertDialog;
import android.content.ClipData;
import android.content.ContentResolver;
import android.content.ContentValues;
import android.content.Intent;
import android.content.SharedPreferences;
import android.graphics.Color;
import android.media.MediaScannerConnection;
import android.net.Uri;
import android.os.Build;
import android.os.Bundle;
import android.os.Environment;
import android.provider.MediaStore;
import android.text.InputType;
import android.util.Base64;
import android.view.Gravity;
import android.view.View;
import android.view.ViewGroup;
import android.webkit.CookieManager;
import android.webkit.JavascriptInterface;
import android.webkit.MimeTypeMap;
import android.webkit.ValueCallback;
import android.webkit.WebChromeClient;
import android.webkit.WebResourceError;
import android.webkit.WebResourceRequest;
import android.webkit.WebSettings;
import android.webkit.WebView;
import android.webkit.WebViewClient;
import android.widget.Button;
import android.widget.EditText;
import android.widget.FrameLayout;
import android.widget.LinearLayout;
import android.widget.ProgressBar;
import android.widget.TextView;
import android.widget.Toast;

import org.json.JSONArray;

import java.io.BufferedReader;
import java.io.File;
import java.io.FileOutputStream;
import java.io.InputStreamReader;
import java.io.OutputStream;
import java.net.HttpURLConnection;
import java.net.URL;
import java.util.ArrayList;
import java.util.List;
import java.util.Locale;
import java.util.Map;
import java.util.concurrent.ConcurrentHashMap;

public class MainActivity extends Activity {

    private static final String APP_VERSION = "1.0.45";
    private static final String PREFS_NAME = "drawing_studio_prefs";
    private static final String KEY_SERVER_URL = "server_url";
    private static final String KEY_HISTORY = "server_history";
    private static final String KEY_CONFIGURED = "configured_once";
    private static final String DEFAULT_SERVER_URL = "http://127.0.0.1:8790";
    private static final int FILE_CHOOSER_REQ = 4001;

    private WebView webView;
    private ProgressBar progressBar;
    private SharedPreferences prefs;
    private ValueCallback<Uri[]> filePathCallback;
    private String currentServerUrl = DEFAULT_SERVER_URL;
    private boolean showingOfflinePage = false;
    private long lastBackPressMs = 0L;

    private final Map<String, StringBuilder> pendingTransfers = new ConcurrentHashMap<>();

    @Override
    protected void onCreate(Bundle savedInstanceState) {
        super.onCreate(savedInstanceState);

        prefs = getSharedPreferences(PREFS_NAME, MODE_PRIVATE);
        currentServerUrl = normalizeUrl(prefs.getString(KEY_SERVER_URL, DEFAULT_SERVER_URL));

        FrameLayout root = new FrameLayout(this);
        root.setBackgroundColor(Color.parseColor("#111827"));
        root.setFitsSystemWindows(true);

        webView = new WebView(this);
        root.addView(webView, new FrameLayout.LayoutParams(
                ViewGroup.LayoutParams.MATCH_PARENT,
                ViewGroup.LayoutParams.MATCH_PARENT
        ));

        progressBar = new ProgressBar(this, null, android.R.attr.progressBarStyleHorizontal);
        progressBar.setMax(100);
        progressBar.setVisibility(View.GONE);
        FrameLayout.LayoutParams pbParams = new FrameLayout.LayoutParams(
                ViewGroup.LayoutParams.MATCH_PARENT,
                8,
                Gravity.TOP
        );
        root.addView(progressBar, pbParams);

        setContentView(root);
        configureWebView();

        loadServerUrl(currentServerUrl);
        if (!prefs.getBoolean(KEY_CONFIGURED, false)) {
            root.post(this::showServerDialog);
        }
    }

    private void configureWebView() {
        CookieManager cookieManager = CookieManager.getInstance();
        cookieManager.setAcceptCookie(true);
        cookieManager.setAcceptThirdPartyCookies(webView, true);

        WebSettings ws = webView.getSettings();
        ws.setJavaScriptEnabled(true);
        ws.setDomStorageEnabled(true);
        ws.setDatabaseEnabled(true);
        ws.setAllowFileAccess(false);
        ws.setAllowContentAccess(true);
        ws.setMediaPlaybackRequiresUserGesture(false);
        ws.setMixedContentMode(WebSettings.MIXED_CONTENT_COMPATIBILITY_MODE);
        ws.setUseWideViewPort(true);
        ws.setLoadWithOverviewMode(true);
        ws.setSupportMultipleWindows(true);
        ws.setJavaScriptCanOpenWindowsAutomatically(true);
        ws.setUserAgentString(ws.getUserAgentString() + " DrawingStudioAndroid/" + APP_VERSION);

        webView.addJavascriptInterface(new AndroidBridge(), "DrawingStudioAndroid");

        webView.setDownloadListener((url, userAgent, contentDisposition, mimetype, contentLength) -> {
            if (url == null) return;
            if (url.startsWith("blob:") || url.startsWith("data:") || isSameServerOrigin(Uri.parse(url))) {
                String safeName = guessFilenameFromDisposition(contentDisposition, mimetype);
                String js = "(async function(){try{"
                        + "const res=await fetch(" + jsonQuote(url) + ",{credentials:'include'});"
                        + "const blob=await res.blob();"
                        + "const rd=new FileReader();"
                        + "rd.onload=()=>{const r=String(rd.result||'');const i=r.indexOf(',');"
                        + "window.DrawingStudioAndroid&&window.DrawingStudioAndroid.saveBase64File(i>=0?r.slice(i+1):r,"
                        + jsonQuote(safeName) + "," + jsonQuote(mimetype != null ? mimetype : "application/octet-stream") + ");};"
                        + "rd.readAsDataURL(blob);"
                        + "}catch(e){console.error(e);}})();";
                webView.evaluateJavascript(js, null);
            } else {
                openExternalUrl(Uri.parse(url));
            }
        });

        webView.setWebViewClient(new WebViewClient() {
            @Override
            public boolean shouldOverrideUrlLoading(WebView view, WebResourceRequest request) {
                Uri uri = request.getUrl();
                if (uri == null) return false;
                String scheme = uri.getScheme() == null ? "" : uri.getScheme().toLowerCase(Locale.US);
                if ("http".equals(scheme) || "https".equals(scheme)) {
                    if (isSameServerOrigin(uri)) {
                        return false;
                    }
                    openExternalUrl(uri);
                    return true;
                }
                openExternalUrl(uri);
                return true;
            }

            @Override
            public void onPageFinished(WebView view, String url) {
                super.onPageFinished(view, url);
                CookieManager.getInstance().flush();
            }

            @Override
            public void onReceivedError(WebView view, WebResourceRequest request, WebResourceError error) {
                super.onReceivedError(view, request, error);
                if (request != null && request.isForMainFrame()) {
                    CharSequence desc = Build.VERSION.SDK_INT >= Build.VERSION_CODES.M ? error.getDescription() : "无法连接到服务器";
                    showOfflinePage(desc != null ? desc.toString() : "无法连接到服务器");
                }
            }
        });

        webView.setWebChromeClient(new WebChromeClient() {
            @Override
            public void onProgressChanged(WebView view, int newProgress) {
                if (newProgress >= 100) {
                    progressBar.setVisibility(View.GONE);
                } else {
                    progressBar.setVisibility(View.VISIBLE);
                    progressBar.setProgress(newProgress);
                }
            }

            @Override
            public boolean onCreateWindow(WebView view, boolean isDialog, boolean isUserGesture, android.os.Message resultMsg) {
                WebView transportView = new WebView(MainActivity.this);
                transportView.setWebViewClient(new WebViewClient() {
                    @Override
                    public boolean shouldOverrideUrlLoading(WebView innerView, WebResourceRequest request) {
                        handlePopupUri(request.getUrl());
                        innerView.destroy();
                        return true;
                    }

                    @Override
                    @SuppressWarnings("deprecation")
                    public boolean shouldOverrideUrlLoading(WebView innerView, String url) {
                        if (url != null) handlePopupUri(Uri.parse(url));
                        innerView.destroy();
                        return true;
                    }
                });
                WebView.WebViewTransport transport = (WebView.WebViewTransport) resultMsg.obj;
                transport.setWebView(transportView);
                resultMsg.sendToTarget();
                return true;
            }

            @Override
            public boolean onShowFileChooser(WebView view, ValueCallback<Uri[]> callback, FileChooserParams params) {
                if (filePathCallback != null) {
                    filePathCallback.onReceiveValue(null);
                }
                filePathCallback = callback;

                Intent intent = new Intent(Intent.ACTION_GET_CONTENT);
                intent.addCategory(Intent.CATEGORY_OPENABLE);
                intent.setType("*/*");
                intent.putExtra(Intent.EXTRA_MIME_TYPES, new String[]{"image/*", "video/*"});
                if (params != null && params.getMode() == FileChooserParams.MODE_OPEN_MULTIPLE) {
                    intent.putExtra(Intent.EXTRA_ALLOW_MULTIPLE, true);
                }
                try {
                    startActivityForResult(Intent.createChooser(intent, "选择参考图或视频"), FILE_CHOOSER_REQ);
                } catch (Exception ex) {
                    filePathCallback.onReceiveValue(null);
                    filePathCallback = null;
                    Toast.makeText(MainActivity.this, "无法打开文件选择器", Toast.LENGTH_SHORT).show();
                    return false;
                }
                return true;
            }
        });
    }

    private void handlePopupUri(Uri uri) {
        if (uri == null) return;
        if (isSameServerOrigin(uri)) {
            webView.loadUrl(uri.toString());
        } else {
            openExternalUrl(uri);
        }
    }

    private void openExternalUrl(Uri uri) {
        try {
            Intent intent = new Intent(Intent.ACTION_VIEW, uri);
            startActivity(intent);
        } catch (Exception ex) {
            Toast.makeText(this, "无法打开外部链接: " + uri, Toast.LENGTH_SHORT).show();
        }
    }

    @Override
    protected void onActivityResult(int requestCode, int resultCode, Intent data) {
        super.onActivityResult(requestCode, resultCode, data);
        if (requestCode != FILE_CHOOSER_REQ || filePathCallback == null) return;
        Uri[] results = null;
        if (resultCode == RESULT_OK && data != null) {
            ClipData clip = data.getClipData();
            if (clip != null && clip.getItemCount() > 0) {
                results = new Uri[clip.getItemCount()];
                for (int i = 0; i < clip.getItemCount(); i++) {
                    results[i] = clip.getItemAt(i).getUri();
                }
            } else if (data.getData() != null) {
                results = new Uri[]{data.getData()};
            }
        }
        filePathCallback.onReceiveValue(results);
        filePathCallback = null;
    }

    @Override
    @SuppressWarnings("deprecation")
    public void onBackPressed() {
        if (!showingOfflinePage && webView.canGoBack()) {
            webView.goBack();
            return;
        }
        long now = System.currentTimeMillis();
        if (now - lastBackPressMs < 2000) {
            super.onBackPressed();
        } else {
            lastBackPressMs = now;
            Toast.makeText(this, "再按一次返回键退出 Drawing Studio", Toast.LENGTH_SHORT).show();
        }
    }

    @Override
    protected void onPause() {
        super.onPause();
        CookieManager.getInstance().flush();
    }

    @Override
    protected void onDestroy() {
        if (webView != null) {
            webView.destroy();
        }
        super.onDestroy();
    }

    private void loadServerUrl(String url) {
        showingOfflinePage = false;
        currentServerUrl = normalizeUrl(url);
        webView.loadUrl(currentServerUrl);
    }

    private void showOfflinePage(String reason) {
        showingOfflinePage = true;
        String safeUrl = escapeHtml(currentServerUrl);
        String safeReason = escapeHtml(reason);
        String html = "<!doctype html><html lang='zh-CN'><head><meta charset='utf-8'/>"
                + "<meta name='viewport' content='width=device-width,initial-scale=1'/>"
                + "<style>"
                + "body{margin:0;padding:24px;font-family:system-ui,-apple-system,sans-serif;background:#111827;color:#f3f4f6;display:flex;align-items:center;justify-content:center;min-height:100vh;box-sizing:border-box}"
                + ".card{max-width:440px;width:100%;background:#1f2937;border:1px solid #374151;border-radius:16px;padding:22px;box-sizing:border-box}"
                + "h2{margin:0 0 8px;font-size:20px}p{margin:8px 0;color:#d1d5db;font-size:14px;line-height:1.55}"
                + "code{background:#0f172a;padding:2px 6px;border-radius:6px;font-size:12.5px;color:#93c5fd;word-break:break-all}"
                + ".box{background:#0f172a;border:1px solid #334155;border-radius:10px;padding:12px;margin:14px 0;font-size:13px;color:#cbd5e1}"
                + ".btns{display:flex;gap:10px;margin-top:16px;flex-wrap:wrap}"
                + "button{flex:1;min-width:130px;border:0;border-radius:10px;padding:12px 14px;font-size:14px;font-weight:600;cursor:pointer}"
                + ".primary{background:#6366f1;color:#fff}.secondary{background:#374151;color:#f9fafb}"
                + "</style></head><body><div class='card'>"
                + "<h2>未连接到 Drawing Studio 服务</h2>"
                + "<p>目标地址：<code>" + safeUrl + "</code></p>"
                + "<p>连接信息：" + safeReason + "</p>"
                + "<div class='box'><strong>手机本地 Termux 用户：</strong><br/>请先切到 Termux 启动服务端，或点击桌面 Termux:Widget 图标：<br/><code>cd ~/drawing-studio && bash ops/start-termux.sh</code><br/><br/><strong>远程 Docker / VPS 用户：</strong><br/>点击下方「切换服务器」填写局域网 IP 或公网 HTTPS 域名。</div>"
                + "<div class='btns'>"
                + "<button class='primary' onclick='window.DrawingStudioAndroid.reloadServer()'>重新连接</button>"
                + "<button class='secondary' onclick='window.DrawingStudioAndroid.openServerSettings()'>切换服务器</button>"
                + "</div></div></body></html>";
        webView.loadDataWithBaseURL(null, html, "text/html", "utf-8", null);
    }

    private void showServerDialog() {
        LinearLayout layout = new LinearLayout(this);
        layout.setOrientation(LinearLayout.VERTICAL);
        int pad = dp(18);
        layout.setPadding(pad, dp(10), pad, dp(4));

        TextView hint = new TextView(this);
        hint.setText("填写 Drawing Studio 后端地址（支持本机 Termux、局域网 Docker 或远程 HTTPS 域名）：");
        hint.setTextSize(13.5f);
        layout.addView(hint);

        EditText input = new EditText(this);
        input.setInputType(InputType.TYPE_TEXT_VARIATION_URI);
        input.setSingleLine(true);
        input.setHint("http://127.0.0.1:8790");
        input.setText(currentServerUrl);
        LinearLayout.LayoutParams inputLp = new LinearLayout.LayoutParams(
                ViewGroup.LayoutParams.MATCH_PARENT,
                ViewGroup.LayoutParams.WRAP_CONTENT
        );
        inputLp.topMargin = dp(10);
        layout.addView(input, inputLp);

        Button localPreset = new Button(this);
        localPreset.setText("填入本机 Termux 默认地址 (http://127.0.0.1:8790)");
        localPreset.setAllCaps(false);
        localPreset.setOnClickListener(v -> input.setText(DEFAULT_SERVER_URL));
        layout.addView(localPreset);

        List<String> history = loadServerHistory();
        if (!history.isEmpty()) {
            TextView histTitle = new TextView(this);
            histTitle.setText("最近使用：");
            histTitle.setTextSize(12.5f);
            LinearLayout.LayoutParams htLp = new LinearLayout.LayoutParams(
                    ViewGroup.LayoutParams.MATCH_PARENT,
                    ViewGroup.LayoutParams.WRAP_CONTENT
            );
            htLp.topMargin = dp(8);
            layout.addView(histTitle, htLp);

            for (String item : history) {
                if (DEFAULT_SERVER_URL.equals(item)) continue;
                Button b = new Button(this);
                b.setText(item);
                b.setAllCaps(false);
                b.setOnClickListener(v -> input.setText(item));
                layout.addView(b);
            }
        }

        TextView probeStatus = new TextView(this);
        probeStatus.setTextSize(12.5f);
        probeStatus.setPadding(0, dp(8), 0, 0);
        layout.addView(probeStatus);

        Button testBtn = new Button(this);
        testBtn.setText("测试连接 (/api/health)");
        testBtn.setAllCaps(false);
        testBtn.setOnClickListener(v -> {
            String candidate = normalizeUrl(input.getText().toString());
            probeStatus.setText("正在探测 " + candidate + " ...");
            new Thread(() -> {
                String result = probeServerHealth(candidate);
                runOnUiThread(() -> probeStatus.setText(result));
            }).start();
        });
        layout.addView(testBtn);

        new AlertDialog.Builder(this)
                .setTitle("服务器设置 · Drawing Studio v" + APP_VERSION)
                .setView(layout)
                .setPositiveButton("连接此服务器", (dialog, which) -> {
                    String next = normalizeUrl(input.getText().toString());
                    saveServerSelection(next);
                    loadServerUrl(next);
                })
                .setNegativeButton("取消", (dialog, which) -> {
                    prefs.edit().putBoolean(KEY_CONFIGURED, true).apply();
                })
                .show();
    }

    private String probeServerHealth(String baseUrl) {
        HttpURLConnection conn = null;
        try {
            URL u = new URL(baseUrl + "/api/health");
            conn = (HttpURLConnection) u.openConnection();
            conn.setConnectTimeout(4500);
            conn.setReadTimeout(4500);
            conn.setRequestMethod("GET");
            int code = conn.getResponseCode();
            if (code >= 200 && code < 300) {
                BufferedReader br = new BufferedReader(new InputStreamReader(conn.getInputStream()));
                String line = br.readLine();
                br.close();
                return "连接成功 (HTTP " + code + ") " + (line != null ? line : "");
            }
            return "服务返回 HTTP " + code;
        } catch (Exception ex) {
            return "连接失败：" + ex.getMessage();
        } finally {
            if (conn != null) conn.disconnect();
        }
    }

    private void saveServerSelection(String url) {
        List<String> list = loadServerHistory();
        list.remove(url);
        list.add(0, url);
        while (list.size() > 5) {
            list.remove(list.size() - 1);
        }
        JSONArray arr = new JSONArray();
        for (String item : list) arr.put(item);
        prefs.edit()
                .putString(KEY_SERVER_URL, url)
                .putString(KEY_HISTORY, arr.toString())
                .putBoolean(KEY_CONFIGURED, true)
                .apply();
    }

    private List<String> loadServerHistory() {
        List<String> list = new ArrayList<>();
        try {
            JSONArray arr = new JSONArray(prefs.getString(KEY_HISTORY, "[]"));
            for (int i = 0; i < arr.length(); i++) {
                String v = arr.optString(i, "").trim();
                if (!v.isEmpty()) list.add(v);
            }
        } catch (Exception ignored) {
        }
        return list;
    }

    private boolean isSameServerOrigin(Uri uri) {
        if (uri == null || uri.getHost() == null) return false;
        Uri server = Uri.parse(currentServerUrl);
        if (server.getHost() == null) return false;
        String uHost = uri.getHost().toLowerCase(Locale.US);
        String sHost = server.getHost().toLowerCase(Locale.US);
        boolean sameHost = uHost.equals(sHost)
                || (("127.0.0.1".equals(uHost) || "localhost".equals(uHost))
                && ("127.0.0.1".equals(sHost) || "localhost".equals(sHost)));
        if (!sameHost) return false;
        int uPort = effectivePort(uri);
        int sPort = effectivePort(server);
        return uPort == sPort;
    }

    private static int effectivePort(Uri uri) {
        int port = uri.getPort();
        if (port != -1) return port;
        return "https".equalsIgnoreCase(uri.getScheme()) ? 443 : 80;
    }

    private static String normalizeUrl(String raw) {
        String s = raw == null ? "" : raw.trim();
        if (s.isEmpty()) return DEFAULT_SERVER_URL;
        if (!s.startsWith("http://") && !s.startsWith("https://")) {
            s = "http://" + s;
        }
        while (s.endsWith("/")) {
            s = s.substring(0, s.length() - 1);
        }
        return s.isEmpty() ? DEFAULT_SERVER_URL : s;
    }

    private static String sanitizeFilename(String name) {
        String clean = name == null ? "" : name.trim().replaceAll("[\\\\/:*?\"<>|\\x00-\\x1F]+", "_");
        return clean.isEmpty() ? "drawing-studio-" + System.currentTimeMillis() + ".png" : clean;
    }

    private static String guessFilenameFromDisposition(String cd, String mimeType) {
        if (cd != null) {
            int idx = cd.toLowerCase(Locale.US).indexOf("filename=");
            if (idx >= 0) {
                String tail = cd.substring(idx + 9).replace("\"", "").split(";")[0].trim();
                if (!tail.isEmpty()) return sanitizeFilename(tail);
            }
        }
        String ext = MimeTypeMap.getSingleton().getExtensionFromMimeType(mimeType);
        return "drawing-studio-" + System.currentTimeMillis() + (ext != null ? "." + ext : ".bin");
    }

    private static String escapeHtml(String s) {
        if (s == null) return "";
        return s.replace("&", "&amp;")
                .replace("<", "&lt;")
                .replace(">", "&gt;")
                .replace("\"", "&quot;");
    }

    private static String jsonQuote(String s) {
        return "\"" + s.replace("\\", "\\\\").replace("\"", "\\\"").replace("\n", "\\n") + "\"";
    }

    private int dp(int value) {
        return Math.round(value * getResources().getDisplayMetrics().density);
    }

    private void writeBytesToDownloads(byte[] data, String filename, String mimeType) {
        String safeName = sanitizeFilename(filename);
        String mime = (mimeType == null || mimeType.isEmpty()) ? "application/octet-stream" : mimeType;
        try {
            if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.Q) {
                ContentResolver resolver = getContentResolver();
                ContentValues values = new ContentValues();
                values.put(MediaStore.Downloads.DISPLAY_NAME, safeName);
                values.put(MediaStore.Downloads.MIME_TYPE, mime);
                values.put(MediaStore.Downloads.RELATIVE_PATH, Environment.DIRECTORY_DOWNLOADS + "/DrawingStudio");
                Uri uri = resolver.insert(MediaStore.Downloads.EXTERNAL_CONTENT_URI, values);
                if (uri == null) throw new IllegalStateException("MediaStore returned null");
                try (OutputStream os = resolver.openOutputStream(uri)) {
                    if (os == null) throw new IllegalStateException("Failed to open download output stream");
                    os.write(data);
                }
            } else {
                writeLegacyDownloads(data, safeName, mime);
            }
            runOnUiThread(() -> Toast.makeText(
                    MainActivity.this,
                    "已保存到 下载/DrawingStudio/" + safeName,
                    Toast.LENGTH_LONG
            ).show());
        } catch (Exception ex) {
            runOnUiThread(() -> Toast.makeText(
                    MainActivity.this,
                    "保存失败：" + ex.getMessage(),
                    Toast.LENGTH_LONG
            ).show());
        }
    }

    @SuppressWarnings("deprecation")
    private void writeLegacyDownloads(byte[] data, String safeName, String mime) throws Exception {
        File dir = new File(Environment.getExternalStoragePublicDirectory(Environment.DIRECTORY_DOWNLOADS), "DrawingStudio");
        if (!dir.exists() && !dir.mkdirs()) {
            dir = getExternalFilesDir(Environment.DIRECTORY_DOWNLOADS);
            if (dir != null && !dir.exists()) dir.mkdirs();
        }
        File outFile = new File(dir, safeName);
        try (FileOutputStream fos = new FileOutputStream(outFile)) {
            fos.write(data);
        }
        MediaScannerConnection.scanFile(this, new String[]{outFile.getAbsolutePath()}, new String[]{mime}, null);
    }

    private class AndroidBridge {
        @JavascriptInterface
        public void openServerSettings() {
            runOnUiThread(MainActivity.this::showServerDialog);
        }

        @JavascriptInterface
        public void reloadServer() {
            runOnUiThread(() -> loadServerUrl(currentServerUrl));
        }

        @JavascriptInterface
        public String getServerUrl() {
            return currentServerUrl;
        }

        @JavascriptInterface
        public String getAppVersion() {
            return APP_VERSION;
        }

        @JavascriptInterface
        public void saveBase64File(String base64Data, String filename, String mimeType) {
            try {
                byte[] bytes = Base64.decode(base64Data, Base64.DEFAULT);
                writeBytesToDownloads(bytes, filename, mimeType);
            } catch (Exception ex) {
                runOnUiThread(() -> Toast.makeText(
                        MainActivity.this,
                        "下载解码失败：" + ex.getMessage(),
                        Toast.LENGTH_LONG
                ).show());
            }
        }

        @JavascriptInterface
        public boolean beginSaveFile(String transferId, String filename, String mimeType) {
            if (transferId == null || transferId.isEmpty()) return false;
            pendingTransfers.put(transferId + ":meta", new StringBuilder(filename + "\n" + (mimeType != null ? mimeType : "application/octet-stream")));
            pendingTransfers.put(transferId + ":data", new StringBuilder());
            return true;
        }

        @JavascriptInterface
        public void appendSaveFileChunk(String transferId, String chunk) {
            StringBuilder sb = pendingTransfers.get(transferId + ":data");
            if (sb != null && chunk != null) {
                sb.append(chunk);
            }
        }

        @JavascriptInterface
        public void finishSaveFile(String transferId) {
            StringBuilder meta = pendingTransfers.remove(transferId + ":meta");
            StringBuilder data = pendingTransfers.remove(transferId + ":data");
            if (meta == null || data == null) return;
            String[] parts = meta.toString().split("\n", 2);
            String filename = parts.length > 0 ? parts[0] : "drawing-studio.bin";
            String mimeType = parts.length > 1 ? parts[1] : "application/octet-stream";
            saveBase64File(data.toString(), filename, mimeType);
        }
    }
}
