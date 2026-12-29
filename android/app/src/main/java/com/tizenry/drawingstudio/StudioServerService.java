package com.tizenry.drawingstudio;

import android.app.Notification;
import android.app.NotificationChannel;
import android.app.NotificationManager;
import android.app.PendingIntent;
import android.app.Service;
import android.content.Context;
import android.content.Intent;
import android.content.pm.PackageInfo;
import android.content.pm.PackageManager;
import android.content.pm.ServiceInfo;
import android.content.res.AssetManager;
import android.os.Build;
import android.os.IBinder;
import android.os.PowerManager;

import com.chaquo.python.PyObject;
import com.chaquo.python.Python;
import com.chaquo.python.android.AndroidPlatform;

import java.io.BufferedReader;
import java.io.File;
import java.io.FileInputStream;
import java.io.FileOutputStream;
import java.io.IOException;
import java.io.InputStream;
import java.io.InputStreamReader;

public class StudioServerService extends Service {

    public static final String ACTION_START = "com.tizenry.drawingstudio.action.START";
    public static final String ACTION_STOP = "com.tizenry.drawingstudio.action.STOP";
    public static final String ACTION_RESTART = "com.tizenry.drawingstudio.action.RESTART";
    public static final String EXTRA_HOST = "host";
    public static final String EXTRA_PORT = "port";

    public static final String STATE_IDLE = "idle";
    public static final String STATE_STARTING = "starting";
    public static final String STATE_RUNNING = "running";
    public static final String STATE_STOPPED = "stopped";
    public static final String STATE_ERROR = "error";

    private static final String CHANNEL_ID = "drawing_studio_server";
    private static final int NOTIFICATION_ID = 1046;

    private String getAppVersionName() {
        try {
            PackageInfo pi = getPackageManager().getPackageInfo(getPackageName(), 0);
            if (pi != null && pi.versionName != null && !pi.versionName.isEmpty()) {
                return pi.versionName;
            }
        } catch (PackageManager.NameNotFoundException ignored) {
        }
        return "1.2.1";
    }

    private long getAppVersionCode() {
        try {
            PackageInfo pi = getPackageManager().getPackageInfo(getPackageName(), 0);
            if (pi != null) {
                return Build.VERSION.SDK_INT >= Build.VERSION_CODES.P ? pi.getLongVersionCode() : pi.versionCode;
            }
        } catch (PackageManager.NameNotFoundException ignored) {
        }
        return 10201L;
    }

    private static volatile String currentState = STATE_IDLE;
    private static volatile String lastError = "";
    private static volatile String activeHost = "127.0.0.1";
    private static volatile int activePort = 8790;
    private static volatile boolean stoppingRequested = false;

    private Thread serverThread;
    private PowerManager.WakeLock wakeLock;

    public static String getState() {
        return currentState;
    }

    public static String getLastError() {
        return lastError;
    }

    public static String getActiveHost() {
        return activeHost;
    }

    public static int getActivePort() {
        return activePort;
    }

    public static File getDataDir(Context ctx) {
        return new File(ctx.getFilesDir(), "studio_data");
    }

    public static File getRootDir(Context ctx) {
        return new File(ctx.getFilesDir(), "studio_root");
    }

    public static File getConfigDir(Context ctx) {
        return new File(ctx.getFilesDir(), "studio_config");
    }

    public static String getLocalPassword(Context ctx) {
        File pwFile = new File(getDataDir(ctx), "admin-password");
        if (!pwFile.isFile()) return "";
        try (BufferedReader br = new BufferedReader(new InputStreamReader(new FileInputStream(pwFile)))) {
            String line = br.readLine();
            return line != null ? line.trim() : "";
        } catch (IOException ex) {
            return "";
        }
    }

    @Override
    public void onCreate() {
        super.onCreate();
        ensureNotificationChannel();
    }

    @Override
    public int onStartCommand(Intent intent, int flags, int startId) {
        String action = intent != null && intent.getAction() != null ? intent.getAction() : ACTION_START;
        String host = intent != null && intent.getStringExtra(EXTRA_HOST) != null
                ? intent.getStringExtra(EXTRA_HOST)
                : activeHost;
        int port = intent != null ? intent.getIntExtra(EXTRA_PORT, activePort) : activePort;

        if (ACTION_STOP.equals(action)) {
            stopEmbeddedServer();
            stopSelf();
            return START_NOT_STICKY;
        }

        promoteForeground("正在启动本地 Drawing Studio 服务...");
        acquireWakeLock();

        if (ACTION_RESTART.equals(action)) {
            stopEmbeddedServerOnly();
        }

        if (serverThread == null || !serverThread.isAlive()) {
            startEmbeddedServer(host, port);
        }
        return START_STICKY;
    }

    @Override
    public void onDestroy() {
        stopEmbeddedServer();
        super.onDestroy();
    }

    @Override
    public IBinder onBind(Intent intent) {
        return null;
    }

    private void startEmbeddedServer(final String host, final int port) {
        stoppingRequested = false;
        activeHost = host;
        activePort = port;
        currentState = STATE_STARTING;
        lastError = "";

        serverThread = new Thread(() -> {
            try {
                File rootDir = getRootDir(this);
                File dataDir = getDataDir(this);
                File configDir = getConfigDir(this);
                if (!dataDir.exists()) dataDir.mkdirs();
                if (!configDir.exists()) configDir.mkdirs();

                extractStudioAssetsIfNeeded(rootDir);

                if (!Python.isStarted()) {
                    Python.start(new AndroidPlatform(getApplicationContext()));
                }

                Python py = Python.getInstance();
                PyObject mod = py.getModule("android_server");
                currentState = STATE_RUNNING;
                updateNotification("运行中 · http://" + ("0.0.0.0".equals(host) ? "127.0.0.1 (LAN)" : host) + ":" + port);

                mod.callAttr(
                        "start_server",
                        rootDir.getAbsolutePath(),
                        dataDir.getAbsolutePath(),
                        configDir.getAbsolutePath(),
                        host,
                        port
                );
                if (!STATE_ERROR.equals(currentState)) {
                    currentState = STATE_STOPPED;
                }
            } catch (Throwable t) {
                if (!stoppingRequested) {
                    currentState = STATE_ERROR;
                    lastError = buildStackSummary(t);
                    updateNotification("内置后端启动失败，请打开应用查看详情");
                } else {
                    currentState = STATE_STOPPED;
                }
            }
        }, "DrawingStudio-Backend");
        serverThread.setDaemon(true);
        serverThread.start();
    }

    private void stopEmbeddedServer() {
        stopEmbeddedServerOnly();
        releaseWakeLock();
        if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.N) {
            stopForeground(STOP_FOREGROUND_REMOVE);
        } else {
            @SuppressWarnings("deprecation")
            boolean dummy = true;
            stopForeground(dummy);
        }
    }

    private void stopEmbeddedServerOnly() {
        stoppingRequested = true;
        try {
            if (Python.isStarted()) {
                Python py = Python.getInstance();
                PyObject mod = py.getModule("android_server");
                mod.callAttr("stop_server", 2.0);
            }
        } catch (Throwable ignored) {
        }
        if (serverThread != null && serverThread.isAlive()) {
            try {
                serverThread.join(1500);
            } catch (InterruptedException ignored) {
            }
        }
        serverThread = null;
        if (!STATE_ERROR.equals(currentState)) {
            currentState = STATE_STOPPED;
        }
    }

    private void extractStudioAssetsIfNeeded(File rootDir) throws IOException {
        String stampName = ".extracted_" + getAppVersionCode();
        File stamp = new File(rootDir, stampName);
        File distIndex = new File(rootDir, "web/dist/index.html");
        if (stamp.isFile() && distIndex.isFile()) {
            return;
        }

        // Remove stale old stamp, frontend bundle, and read-only bundled workflows (never touch dataDir/workflows)
        File oldDist = new File(rootDir, "web/dist");
        if (oldDist.exists()) {
            deleteRecursive(oldDist);
        }
        File oldWorkflows = new File(rootDir, "workflows");
        if (oldWorkflows.exists()) {
            deleteRecursive(oldWorkflows);
        }
        if (rootDir.exists()) {
            File[] children = rootDir.listFiles();
            if (children != null) {
                for (File c : children) {
                    if (c.getName().startsWith(".extracted_")) {
                        c.delete();
                    }
                }
            }
        } else {
            rootDir.mkdirs();
        }

        copyAssetTree(getAssets(), "studio", rootDir);
        try (FileOutputStream fos = new FileOutputStream(stamp)) {
            fos.write((getAppVersionName() + "\n").getBytes());
        }
    }

    private static void copyAssetTree(AssetManager am, String assetPath, File dst) throws IOException {
        String[] children = am.list(assetPath);
        if (children != null && children.length > 0) {
            if (!dst.exists() && !dst.mkdirs()) {
                throw new IOException("Cannot create dir: " + dst);
            }
            for (String child : children) {
                copyAssetTree(am, assetPath + "/" + child, new File(dst, child));
            }
        } else {
            File parent = dst.getParentFile();
            if (parent != null && !parent.exists()) parent.mkdirs();
            try (InputStream is = am.open(assetPath); FileOutputStream fos = new FileOutputStream(dst)) {
                byte[] buf = new byte[16384];
                int n;
                while ((n = is.read(buf)) > 0) {
                    fos.write(buf, 0, n);
                }
            } catch (IOException ignored) {
                // Might be an empty asset directory; safe to ignore if directory creation succeeded
            }
        }
    }

    private static void deleteRecursive(File target) {
        if (target == null || !target.exists()) return;
        File[] list = target.listFiles();
        if (list != null) {
            for (File f : list) deleteRecursive(f);
        }
        target.delete();
    }

    private static String buildStackSummary(Throwable t) {
        StringBuilder sb = new StringBuilder();
        sb.append(t.getClass().getSimpleName()).append(": ").append(t.getMessage()).append('\n');
        Throwable cur = t.getCause();
        while (cur != null) {
            sb.append("Caused by: ").append(cur.getClass().getSimpleName()).append(": ").append(cur.getMessage()).append('\n');
            cur = cur.getCause();
        }
        return sb.toString();
    }

    private void ensureNotificationChannel() {
        NotificationManager nm = (NotificationManager) getSystemService(NOTIFICATION_SERVICE);
        if (nm != null && nm.getNotificationChannel(CHANNEL_ID) == null) {
            NotificationChannel ch = new NotificationChannel(
                    CHANNEL_ID,
                    "Drawing Studio 后台服务",
                    NotificationManager.IMPORTANCE_LOW
            );
            ch.setDescription("保持 Drawing Studio 本地后端、任务队列与抢卡协程持续运行");
            nm.createNotificationChannel(ch);
        }
    }

    private Notification buildNotification(String text) {
        Intent openIntent = new Intent(this, MainActivity.class);
        openIntent.setFlags(Intent.FLAG_ACTIVITY_SINGLE_TOP | Intent.FLAG_ACTIVITY_CLEAR_TOP);
        PendingIntent openPi = PendingIntent.getActivity(
                this,
                0,
                openIntent,
                PendingIntent.FLAG_UPDATE_CURRENT | PendingIntent.FLAG_IMMUTABLE
        );

        Intent stopIntent = new Intent(this, StudioServerService.class);
        stopIntent.setAction(ACTION_STOP);
        PendingIntent stopPi = PendingIntent.getService(
                this,
                1,
                stopIntent,
                PendingIntent.FLAG_UPDATE_CURRENT | PendingIntent.FLAG_IMMUTABLE
        );

        Notification.Action stopAction = new Notification.Action.Builder(
                null,
                "停止服务",
                stopPi
        ).build();

        return new Notification.Builder(this, CHANNEL_ID)
                .setContentTitle("Drawing Studio v" + getAppVersionName())
                .setContentText(text)
                .setSmallIcon(R.mipmap.ic_launcher)
                .setOngoing(true)
                .setContentIntent(openPi)
                .addAction(stopAction)
                .build();
    }

    private void promoteForeground(String text) {
        Notification n = buildNotification(text);
        if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.Q) {
            startForeground(NOTIFICATION_ID, n, ServiceInfo.FOREGROUND_SERVICE_TYPE_DATA_SYNC);
        } else {
            startForeground(NOTIFICATION_ID, n);
        }
    }

    private void updateNotification(String text) {
        NotificationManager nm = (NotificationManager) getSystemService(NOTIFICATION_SERVICE);
        if (nm != null) {
            nm.notify(NOTIFICATION_ID, buildNotification(text));
        }
    }

    private void acquireWakeLock() {
        try {
            if (wakeLock == null) {
                PowerManager pm = (PowerManager) getSystemService(POWER_SERVICE);
                if (pm != null) {
                    wakeLock = pm.newWakeLock(PowerManager.PARTIAL_WAKE_LOCK, "DrawingStudio::BackendLock");
                    wakeLock.setReferenceCounted(false);
                }
            }
            if (wakeLock != null && !wakeLock.isHeld()) {
                wakeLock.acquire(6 * 60 * 60 * 1000L);
            }
        } catch (Throwable ignored) {
        }
    }

    private void releaseWakeLock() {
        try {
            if (wakeLock != null && wakeLock.isHeld()) {
                wakeLock.release();
            }
        } catch (Throwable ignored) {
        }
    }
}
