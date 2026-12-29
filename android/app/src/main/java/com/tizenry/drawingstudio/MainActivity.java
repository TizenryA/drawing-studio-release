package com.tizenry.drawingstudio;

import android.Manifest;
import android.app.Activity;
import android.app.AlertDialog;
import android.content.ClipData;
import android.content.ClipboardManager;
import android.content.ContentResolver;
import android.content.ContentValues;
import android.content.Intent;
import android.content.SharedPreferences;
import android.content.pm.PackageInfo;
import android.content.pm.PackageManager;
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
import android.widget.CheckBox;
import android.widget.EditText;
import android.widget.FrameLayout;
import android.widget.LinearLayout;
import android.widget.ProgressBar;
import android.widget.RadioButton;
import android.widget.RadioGroup;
import android.widget.ScrollView;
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
import java.util.concurrent.atomic.AtomicInteger;

public class MainActivity extends Activity {

    private static final String PREFS_NAME = "drawing_studio_prefs";

    private String getAppVersion() {
        try {
            PackageInfo pi = getPackageManager().getPackageInfo(getPackageName(), 0);
            if (pi != null && pi.versionName != null && !pi.versionName.isEmpty()) {
                return pi.versionName;
            }
        } catch (PackageManager.NameNotFoundException ignored) {
        }
        return "1.2.1";
    }
    private static final String KEY_MODE = "run_mode";
    private static final String KEY_EMBEDDED_LAN = "embedded_lan";
    private static final String KEY_SERVER_URL = "server_url";
    private static final String KEY_HISTORY = "server_history";
    private static final String KEY_ASKED_NOTIF = "asked_notif";
    private static final String MODE_EMBEDDED = "embedded";
    private static final String MODE_REMOTE = "remote";
    private static final String EMBEDDED_URL = "http://127.0.0.1:8790";
    private static final int EMBEDDED_PORT = 8790;
    private static final int FILE_CHOOSER_REQ = 4001;
    private static final int NOTIF_PERM_REQ = 4002;

    private WebView webView;
    private ProgressBar progressBar;
    private SharedPreferences prefs;
    private ValueCallback<Uri[]> filePathCallback;

    private String currentMode = MODE_EMBEDDED;
    private boolean embeddedLan = false;
    private String remoteServerUrl = EMBEDDED_URL;
    private String currentServerUrl = EMBEDDED_URL;
    private volatile String currentLoadedUrl = "";
    private boolean showingSplashOrError = false;
    private long lastBackPressMs = 0L;
    private final AtomicInteger bootEpoch = new AtomicInteger(0);

    private final Map<String, StringBuilder> pendingTransfers = new ConcurrentHashMap<>();

    @Override
    protected void onCreate(Bundle savedInstanceState) {
        super.onCreate(savedInstanceState);

        prefs = getSharedPreferences(PREFS_NAME, MODE_PRIVATE);
        currentMode = prefs.getString(KEY_MODE, MODE_EMBEDDED);
        embeddedLan = prefs.getBoolean(KEY_EMBEDDED_LAN, false);
        remoteServerUrl = normalizeUrl(prefs.getString(KEY_SERVER_URL, EMBEDDED_URL));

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
        maybeRequestNotificationPermission();
        applyActiveMode(false);
    }

    private void maybeRequestNotificationPermission() {
        if (Build.VERSION.SDK_INT >= 33 && MODE_EMBEDDED.equals(currentMode)) {
            if (checkSelfPermission(Manifest.permission.POST_NOTIFICATIONS) != PackageManager.PERMISSION_GRANTED
                    && !prefs.getBoolean(KEY_ASKED_NOTIF, false)) {
                prefs.edit().putBoolean(KEY_ASKED_NOTIF, true).apply();
                requestPermissions(new String[]{Manifest.permission.POST_NOTIFICATIONS}, NOTIF_PERM_REQ);
            }
        }
    }

    private void applyActiveMode(boolean forceRestartEmbedded) {
        if (MODE_EMBEDDED.equals(currentMode)) {
            currentServerUrl = EMBEDDED_URL;
            bootEmbeddedAndLoad(forceRestartEmbedded);
        } else {
            bootEpoch.incrementAndGet();
            currentServerUrl = remoteServerUrl;
            loadServerUrl(currentServerUrl);
        }
    }

    private void bootEmbeddedAndLoad(boolean forceRestart) {
        final int epoch = bootEpoch.incrementAndGet();
        showBootingSplash();

        Intent svc = new Intent(this, StudioServerService.class);
        svc.setAction(forceRestart ? StudioServerService.ACTION_RESTART : StudioServerService.ACTION_START);
        svc.putExtra(StudioServerService.EXTRA_HOST, embeddedLan ? "0.0.0.0" : "127.0.0.1");
        svc.putExtra(StudioServerService.EXTRA_PORT, EMBEDDED_PORT);
        if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.O) {
            startForegroundService(svc);
        } else {
            startService(svc);
        }

        new Thread(() -> {
            long deadline = System.currentTimeMillis() + 60000L;
            while (System.currentTimeMillis() < deadline) {
                if (epoch != bootEpoch.get() || isFinishing() || isDestroyed()) {
                    return;
                }
                String st = StudioServerService.getState();
                if (StudioServerService.STATE_ERROR.equals(st)) {
                    String err = StudioServerService.getLastError();
                    runOnUiThread(() -> {
                        if (epoch == bootEpoch.get()) showEmbeddedErrorPage(err);
                    });
                    return;
                }
                if (checkHealthOk(EMBEDDED_URL)) {
                    runOnUiThread(() -> {
                        if (epoch == bootEpoch.get()) loadServerUrl(EMBEDDED_URL);
                    });
                    return;
                }
                try {
                    Thread.sleep(300L);
                } catch (InterruptedException ignored) {
                    return;
                }
            }
            if (epoch == bootEpoch.get()) {
                String err = StudioServerService.getLastError();
                runOnUiThread(() -> showEmbeddedErrorPage(
                        err != null && !err.isEmpty() ? err : "内置服务启动超时，请重试启动或切换为远程服务器。"
                ));
            }
        }, "EmbeddedWaiter-" + epoch).start();
    }

    private void stopEmbeddedService() {
        Intent svc = new Intent(this, StudioServerService.class);
        svc.setAction(StudioServerService.ACTION_STOP);
        startService(svc);
    }

    private static boolean checkHealthOk(String baseUrl) {
        HttpURLConnection conn = null;
        try {
            URL u = new URL(baseUrl + "/api/health");
            conn = (HttpURLConnection) u.openConnection();
            conn.setConnectTimeout(1200);
            conn.setReadTimeout(1200);
            conn.setRequestMethod("GET");
            return conn.getResponseCode() == 200;
        } catch (Exception ignored) {
            return false;
        } finally {
            if (conn != null) conn.disconnect();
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
        ws.setUserAgentString(ws.getUserAgentString() + " DrawingStudioAndroid/" + getAppVersion());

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
                currentLoadedUrl = url != null ? url : "";
                CookieManager.getInstance().flush();
            }

            @Override
            public void onReceivedError(WebView view, WebResourceRequest request, WebResourceError error) {
                super.onReceivedError(view, request, error);
                if (request != null && request.isForMainFrame() && !showingSplashOrError) {
                    CharSequence desc = Build.VERSION.SDK_INT >= Build.VERSION_CODES.M ? error.getDescription() : "无法连接到服务器";
                    if (MODE_EMBEDDED.equals(currentMode)) {
                        String svcErr = StudioServerService.getLastError();
                        showEmbeddedErrorPage(svcErr != null && !svcErr.isEmpty() ? svcErr : String.valueOf(desc));
                    } else {
                        showOfflinePage(desc != null ? desc.toString() : "无法连接到服务器");
                    }
                }
            }
        });

        webView.setWebChromeClient(new WebChromeClient() {
            @Override
            public void onProgressChanged(WebView view, int newProgress) {
                if (newProgress >= 100 || showingSplashOrError) {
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

                String[] acceptTypes = (params != null) ? params.getAcceptTypes() : null;
                boolean hasNonEmptyAccept = false;
                boolean wantsJson = false;
                boolean onlyMedia = true;
                List<String> mediaMimes = new ArrayList<>();
                if (acceptTypes != null) {
                    for (String raw : acceptTypes) {
                        if (raw == null) continue;
                        for (String part : raw.split(",")) {
                            String token = part.trim().toLowerCase(Locale.ROOT);
                            if (token.isEmpty()) continue;
                            hasNonEmptyAccept = true;
                            if (token.contains("json")) {
                                wantsJson = true;
                                onlyMedia = false;
                            } else if (token.equals("*/*") || token.equals("*")) {
                                onlyMedia = false;
                            } else if (token.startsWith("image/") || token.startsWith("video/")) {
                                if (!mediaMimes.contains(token)) mediaMimes.add(token);
                            } else if (token.matches("\\.(png|jpe?g|webp|gif|bmp|avif)")) {
                                if (!mediaMimes.contains("image/*")) mediaMimes.add("image/*");
                            } else if (token.matches("\\.(mp4|webm|mov|mkv|avi)")) {
                                if (!mediaMimes.contains("video/*")) mediaMimes.add("video/*");
                            } else {
                                onlyMedia = false;
                            }
                        }
                    }
                }

                String chooserTitle;
                if (hasNonEmptyAccept && onlyMedia && !mediaMimes.isEmpty()) {
                    intent.putExtra(Intent.EXTRA_MIME_TYPES, mediaMimes.toArray(new String[0]));
                    chooserTitle = "选择参考图或视频";
                } else {
                    chooserTitle = wantsJson ? "选择 JSON 文件" : "选择文件";
                }
                if (params != null && params.getMode() == FileChooserParams.MODE_OPEN_MULTIPLE) {
                    intent.putExtra(Intent.EXTRA_ALLOW_MULTIPLE, true);
                }
                try {
                    startActivityForResult(Intent.createChooser(intent, chooserTitle), FILE_CHOOSER_REQ);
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
        if (!showingSplashOrError && webView.canGoBack()) {
            webView.goBack();
            return;
        }
        long now = System.currentTimeMillis();
        if (now - lastBackPressMs < 2000) {
            super.onBackPressed();
        } else {
            lastBackPressMs = now;
            Toast.makeText(this, "再按一次返回键退出 Drawing Studio（服务保持运行）", Toast.LENGTH_SHORT).show();
        }
    }

    @Override
    protected void onPause() {
        super.onPause();
        CookieManager.getInstance().flush();
    }

    @Override
    protected void onDestroy() {
        bootEpoch.incrementAndGet();
        if (webView != null) {
            webView.destroy();
        }
        super.onDestroy();
    }

    private void loadServerUrl(String url) {
        showingSplashOrError = false;
        currentServerUrl = normalizeUrl(url);
        webView.loadUrl(currentServerUrl);
    }

    private void showBootingSplash() {
        showingSplashOrError = true;
        currentLoadedUrl = "";
        String html = "<!doctype html><html lang='zh-CN'><head><meta charset='utf-8'/>"
                + "<meta name='viewport' content='width=device-width,initial-scale=1'/>"
                + "<style>"
                + "body{margin:0;padding:24px;font-family:system-ui,-apple-system,sans-serif;background:#111827;color:#f3f4f6;display:flex;align-items:center;justify-content:center;min-height:100vh;box-sizing:border-box}"
                + ".card{max-width:400px;width:100%;background:#1f2937;border:1px solid #374151;border-radius:16px;padding:24px;text-align:center;box-sizing:border-box}"
                + ".spin{width:38px;height:38px;margin:0 auto 16px;border:3px solid #374151;border-top-color:#818cf8;border-radius:50%;animation:sp 0.8s linear infinite}"
                + "@keyframes sp{to{transform:rotate(360deg)}}"
                + "h2{margin:0 0 8px;font-size:19px}p{margin:6px 0;color:#9ca3af;font-size:13.5px;line-height:1.5}"
                + ".btn{margin-top:16px;border:0;border-radius:10px;padding:10px 16px;background:#374151;color:#f9fafb;font-size:13px;cursor:pointer}"
                + "</style></head><body><div class='card'>"
                + "<div class='spin'></div>"
                + "<h2>正在启动内置 Drawing Studio v" + getAppVersion() + "</h2>"
                + "<p>首次启动需解压预置工作流与初始化本地 Python / SQLite 引擎，通常需要 3~8 秒...</p>"
                + "<button class='btn' onclick='window.DrawingStudioAndroid.openServerSettings()'>切换远程服务器</button>"
                + "</div></body></html>";
        webView.loadDataWithBaseURL(null, html, "text/html", "utf-8", null);
    }

    private void showEmbeddedErrorPage(String reason) {
        showingSplashOrError = true;
        currentLoadedUrl = "";
        String safeReason = escapeHtml(reason);
        String html = "<!doctype html><html lang='zh-CN'><head><meta charset='utf-8'/>"
                + "<meta name='viewport' content='width=device-width,initial-scale=1'/>"
                + "<style>"
                + "body{margin:0;padding:20px;font-family:system-ui,-apple-system,sans-serif;background:#111827;color:#f3f4f6;display:flex;align-items:center;justify-content:center;min-height:100vh;box-sizing:border-box}"
                + ".card{max-width:460px;width:100%;background:#1f2937;border:1px solid #374151;border-radius:16px;padding:20px;box-sizing:border-box}"
                + "h2{margin:0 0 8px;font-size:19px;color:#fca5a5}pre{background:#0f172a;border:1px solid #334155;border-radius:10px;padding:12px;color:#cbd5e1;font-size:12px;white-space:pre-wrap;word-break:break-all;max-height:240px;overflow:auto}"
                + ".btns{display:flex;gap:10px;margin-top:16px;flex-wrap:wrap}"
                + "button{flex:1;min-width:130px;border:0;border-radius:10px;padding:12px 14px;font-size:14px;font-weight:600;cursor:pointer}"
                + ".primary{background:#6366f1;color:#fff}.secondary{background:#374151;color:#f9fafb}"
                + "</style></head><body><div class='card'>"
                + "<h2>内置后端未能就绪</h2>"
                + "<pre>" + safeReason + "</pre>"
                + "<div class='btns'>"
                + "<button class='primary' onclick='window.DrawingStudioAndroid.restartEmbeddedServer()'>重试启动内置后端</button>"
                + "<button class='secondary' onclick='window.DrawingStudioAndroid.openServerSettings()'>切换运行模式 / 服务器</button>"
                + "</div></div></body></html>";
        webView.loadDataWithBaseURL(null, html, "text/html", "utf-8", null);
    }

    private void showOfflinePage(String reason) {
        showingSplashOrError = true;
        currentLoadedUrl = "";
        String safeUrl = escapeHtml(currentServerUrl);
        String safeReason = escapeHtml(reason);
        String html = "<!doctype html><html lang='zh-CN'><head><meta charset='utf-8'/>"
                + "<meta name='viewport' content='width=device-width,initial-scale=1'/>"
                + "<style>"
                + "body{margin:0;padding:24px;font-family:system-ui,-apple-system,sans-serif;background:#111827;color:#f3f4f6;display:flex;align-items:center;justify-content:center;min-height:100vh;box-sizing:border-box}"
                + ".card{max-width:440px;width:100%;background:#1f2937;border:1px solid #374151;border-radius:16px;padding:22px;box-sizing:border-box}"
                + "h2{margin:0 0 8px;font-size:20px}p{margin:8px 0;color:#d1d5db;font-size:14px;line-height:1.55}"
                + "code{background:#0f172a;padding:2px 6px;border-radius:6px;font-size:12.5px;color:#93c5fd;word-break:break-all}"
                + ".btns{display:flex;gap:10px;margin-top:16px;flex-wrap:wrap}"
                + "button{flex:1;min-width:130px;border:0;border-radius:10px;padding:12px 14px;font-size:14px;font-weight:600;cursor:pointer}"
                + ".primary{background:#6366f1;color:#fff}.secondary{background:#374151;color:#f9fafb}"
                + "</style></head><body><div class='card'>"
                + "<h2>未连接到远程 Drawing Studio</h2>"
                + "<p>目标地址：<code>" + safeUrl + "</code></p>"
                + "<p>连接信息：" + safeReason + "</p>"
                + "<div class='btns'>"
                + "<button class='primary' onclick='window.DrawingStudioAndroid.reloadServer()'>重新连接</button>"
                + "<button class='secondary' onclick='window.DrawingStudioAndroid.openServerSettings()'>切回内置后端或更换地址</button>"
                + "</div></div></body></html>";
        webView.loadDataWithBaseURL(null, html, "text/html", "utf-8", null);
    }

    private void showServerDialog() {
        ScrollView scroll = new ScrollView(this);
        LinearLayout layout = new LinearLayout(this);
        layout.setOrientation(LinearLayout.VERTICAL);
        int pad = dp(18);
        layout.setPadding(pad, dp(10), pad, dp(8));
        scroll.addView(layout);

        RadioGroup modeGroup = new RadioGroup(this);
        modeGroup.setOrientation(LinearLayout.VERTICAL);

        RadioButton rbEmbedded = new RadioButton(this);
        rbEmbedded.setText("内置全栈模式（推荐 · 手机独立运行，免 Termux）");
        rbEmbedded.setId(View.generateViewId());

        RadioButton rbRemote = new RadioButton(this);
        rbRemote.setText("远程服务器模式（连接 Termux / Docker / VPS）");
        rbRemote.setId(View.generateViewId());

        modeGroup.addView(rbEmbedded);
        modeGroup.addView(rbRemote);
        layout.addView(modeGroup);

        // Embedded section
        LinearLayout embeddedBox = new LinearLayout(this);
        embeddedBox.setOrientation(LinearLayout.VERTICAL);
        embeddedBox.setPadding(dp(8), dp(8), dp(8), dp(4));

        CheckBox lanCheck = new CheckBox(this);
        lanCheck.setText("允许同局域网设备访问 (绑定 0.0.0.0:8790)");
        lanCheck.setChecked(embeddedLan);
        embeddedBox.addView(lanCheck);

        TextView pwInfo = new TextView(this);
        pwInfo.setTextSize(12.5f);
        String pw = StudioServerService.getLocalPassword(this);
        pwInfo.setText(pw.isEmpty() ? "本机初始密码将在首次启动内置后端后自动生成。" : "本机管理员初始密码：" + pw);
        pwInfo.setPadding(0, dp(6), 0, dp(6));
        embeddedBox.addView(pwInfo);

        Button copyPwBtn = new Button(this);
        copyPwBtn.setText("复制本机初始密码");
        copyPwBtn.setAllCaps(false);
        copyPwBtn.setEnabled(!pw.isEmpty());
        copyPwBtn.setOnClickListener(v -> {
            String curPw = StudioServerService.getLocalPassword(this);
            if (!curPw.isEmpty()) {
                ClipboardManager cm = (ClipboardManager) getSystemService(CLIPBOARD_SERVICE);
                if (cm != null) {
                    cm.setPrimaryClip(ClipData.newPlainText("Drawing Studio Password", curPw));
                    Toast.makeText(this, "已复制管理员密码：" + curPw, Toast.LENGTH_LONG).show();
                }
            }
        });
        embeddedBox.addView(copyPwBtn);

        Button restartBtn = new Button(this);
        restartBtn.setText("立即重启内置后端");
        restartBtn.setAllCaps(false);
        embeddedBox.addView(restartBtn);
        layout.addView(embeddedBox);

        // Remote section
        LinearLayout remoteBox = new LinearLayout(this);
        remoteBox.setOrientation(LinearLayout.VERTICAL);
        remoteBox.setPadding(dp(8), dp(8), dp(8), dp(4));

        EditText input = new EditText(this);
        input.setInputType(InputType.TYPE_TEXT_VARIATION_URI);
        input.setSingleLine(true);
        input.setHint("http://127.0.0.1:8790 或 https://...");
        input.setText(remoteServerUrl);
        remoteBox.addView(input);

        Button termuxPreset = new Button(this);
        termuxPreset.setText("填入本机 Termux 地址 (http://127.0.0.1:8790)");
        termuxPreset.setAllCaps(false);
        termuxPreset.setOnClickListener(v -> input.setText(EMBEDDED_URL));
        remoteBox.addView(termuxPreset);

        List<String> history = loadServerHistory();
        for (String item : history) {
            if (EMBEDDED_URL.equals(item)) continue;
            Button b = new Button(this);
            b.setText("历史：" + item);
            b.setAllCaps(false);
            b.setOnClickListener(v -> input.setText(item));
            remoteBox.addView(b);
        }

        TextView probeStatus = new TextView(this);
        probeStatus.setTextSize(12.5f);
        probeStatus.setPadding(0, dp(6), 0, dp(4));
        remoteBox.addView(probeStatus);

        Button testBtn = new Button(this);
        testBtn.setText("测试远程连通 (/api/health)");
        testBtn.setAllCaps(false);
        testBtn.setOnClickListener(v -> {
            String candidate = normalizeUrl(input.getText().toString());
            probeStatus.setText("正在探测 " + candidate + " ...");
            new Thread(() -> {
                String result = probeServerHealth(candidate);
                runOnUiThread(() -> probeStatus.setText(result));
            }).start();
        });
        remoteBox.addView(testBtn);
        layout.addView(remoteBox);

        Runnable syncVisibility = () -> {
            boolean isEmb = rbEmbedded.isChecked();
            embeddedBox.setVisibility(isEmb ? View.VISIBLE : View.GONE);
            remoteBox.setVisibility(isEmb ? View.GONE : View.VISIBLE);
        };
        if (MODE_REMOTE.equals(currentMode)) {
            rbRemote.setChecked(true);
        } else {
            rbEmbedded.setChecked(true);
        }
        syncVisibility.run();
        modeGroup.setOnCheckedChangeListener((g, id) -> syncVisibility.run());

        AlertDialog dialog = new AlertDialog.Builder(this)
                .setTitle("运行模式与服务器 · Drawing Studio v" + getAppVersion())
                .setView(scroll)
                .setPositiveButton("保存并应用", (d, w) -> {
                    if (rbEmbedded.isChecked()) {
                        boolean prevLan = embeddedLan;
                        String prevMode = currentMode;
                        currentMode = MODE_EMBEDDED;
                        embeddedLan = lanCheck.isChecked();
                        prefs.edit()
                                .putString(KEY_MODE, MODE_EMBEDDED)
                                .putBoolean(KEY_EMBEDDED_LAN, embeddedLan)
                                .apply();
                        boolean needRestart = !MODE_EMBEDDED.equals(prevMode) || prevLan != embeddedLan;
                        applyActiveMode(needRestart);
                    } else {
                        String nextUrl = normalizeUrl(input.getText().toString());
                        currentMode = MODE_REMOTE;
                        remoteServerUrl = nextUrl;
                        saveRemoteSelection(nextUrl);
                        stopEmbeddedService();
                        applyActiveMode(false);
                    }
                })
                .setNegativeButton("取消", null)
                .create();

        restartBtn.setOnClickListener(v -> {
            dialog.dismiss();
            currentMode = MODE_EMBEDDED;
            embeddedLan = lanCheck.isChecked();
            prefs.edit()
                    .putString(KEY_MODE, MODE_EMBEDDED)
                    .putBoolean(KEY_EMBEDDED_LAN, embeddedLan)
                    .apply();
            applyActiveMode(true);
        });

        dialog.show();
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

    private void saveRemoteSelection(String url) {
        List<String> list = loadServerHistory();
        list.remove(url);
        list.add(0, url);
        while (list.size() > 5) {
            list.remove(list.size() - 1);
        }
        JSONArray arr = new JSONArray();
        for (String item : list) arr.put(item);
        prefs.edit()
                .putString(KEY_MODE, MODE_REMOTE)
                .putString(KEY_SERVER_URL, url)
                .putString(KEY_HISTORY, arr.toString())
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
        return effectivePort(uri) == effectivePort(server);
    }

    private static boolean isLocalLoopbackUrl(String rawUrl) {
        if (rawUrl == null || rawUrl.isEmpty()) return false;
        try {
            Uri u = Uri.parse(rawUrl);
            String host = u.getHost();
            return ("127.0.0.1".equals(host) || "localhost".equalsIgnoreCase(host))
                    && effectivePort(u) == EMBEDDED_PORT;
        } catch (Exception ex) {
            return false;
        }
    }

    private static int effectivePort(Uri uri) {
        int port = uri.getPort();
        if (port != -1) return port;
        return "https".equalsIgnoreCase(uri.getScheme()) ? 443 : 80;
    }

    private static String normalizeUrl(String raw) {
        String s = raw == null ? "" : raw.trim();
        if (s.isEmpty()) return EMBEDDED_URL;
        if (!s.startsWith("http://") && !s.startsWith("https://")) {
            s = "http://" + s;
        }
        while (s.endsWith("/")) {
            s = s.substring(0, s.length() - 1);
        }
        return s.isEmpty() ? EMBEDDED_URL : s;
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
        public String getMode() {
            return currentMode;
        }

        @JavascriptInterface
        public String getLocalAdminPassword() {
            if (!MODE_EMBEDDED.equals(currentMode)) return "";
            if (!isLocalLoopbackUrl(currentLoadedUrl)) return "";
            return StudioServerService.getLocalPassword(MainActivity.this);
        }

        @JavascriptInterface
        public void restartEmbeddedServer() {
            runOnUiThread(() -> {
                currentMode = MODE_EMBEDDED;
                applyActiveMode(true);
            });
        }

        @JavascriptInterface
        public void openServerSettings() {
            runOnUiThread(MainActivity.this::showServerDialog);
        }

        @JavascriptInterface
        public void reloadServer() {
            runOnUiThread(() -> {
                if (MODE_EMBEDDED.equals(currentMode)) {
                    applyActiveMode(false);
                } else {
                    loadServerUrl(currentServerUrl);
                }
            });
        }

        @JavascriptInterface
        public String getServerUrl() {
            return currentServerUrl;
        }

        @JavascriptInterface
        public String getAppVersion() {
            return MainActivity.this.getAppVersion();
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
