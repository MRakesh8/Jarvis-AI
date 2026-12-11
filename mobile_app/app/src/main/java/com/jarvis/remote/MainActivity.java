package com.jarvis.remote;

import android.Manifest;
import android.annotation.SuppressLint;
import android.bluetooth.BluetoothAdapter;
import android.bluetooth.BluetoothDevice;
import android.bluetooth.BluetoothSocket;
import android.content.ClipData;
import android.content.ClipboardManager;
import android.content.Context;
import android.content.Intent;
import android.content.pm.PackageManager;
import android.content.res.Configuration;
import android.database.Cursor;
import android.graphics.Bitmap;
import android.graphics.BitmapFactory;
import android.media.AudioFormat;
import android.media.AudioRecord;
import android.media.MediaRecorder;
import android.net.Uri;
import android.os.Build;
import android.os.Bundle;
import android.os.Environment;
import android.os.Handler;
import android.os.Looper;
import android.provider.OpenableColumns;
import android.provider.Settings;
import android.speech.RecognitionListener;
import android.speech.RecognizerIntent;
import android.speech.SpeechRecognizer;
import android.speech.tts.TextToSpeech;
import android.speech.tts.UtteranceProgressListener;
import android.view.MotionEvent;
import android.view.ScaleGestureDetector;
import android.view.View;
import android.widget.ArrayAdapter;
import android.widget.Button;
import android.widget.CheckBox;
import android.widget.EditText;
import android.widget.ImageView;
import android.widget.LinearLayout;
import android.widget.ListView;
import android.widget.ProgressBar;
import android.widget.ScrollView;
import android.widget.SeekBar;
import android.widget.TextView;
import android.widget.Toast;

import androidx.activity.result.ActivityResultLauncher;
import androidx.activity.result.contract.ActivityResultContracts;
import androidx.annotation.NonNull;
import androidx.appcompat.app.AlertDialog;
import androidx.appcompat.app.AppCompatActivity;
import androidx.biometric.BiometricManager;
import androidx.biometric.BiometricPrompt;
import androidx.core.content.ContextCompat;
import androidx.core.content.FileProvider;
import androidx.core.graphics.Insets;
import androidx.core.view.ViewCompat;
import androidx.core.view.WindowCompat;
import androidx.core.view.WindowInsetsCompat;
import androidx.core.view.WindowInsetsControllerCompat;

import com.google.android.material.bottomnavigation.BottomNavigationView;
import com.journeyapps.barcodescanner.ScanContract;
import com.journeyapps.barcodescanner.ScanOptions;

import org.json.JSONArray;
import org.json.JSONObject;

import java.io.ByteArrayOutputStream;
import java.io.File;
import java.io.FileOutputStream;
import java.io.InputStream;
import java.io.OutputStream;
import java.lang.reflect.Method;
import java.security.MessageDigest;
import java.util.ArrayList;
import java.util.List;
import java.util.Locale;
import java.util.Set;
import java.util.concurrent.ExecutorService;
import java.util.concurrent.Executors;

import okhttp3.Response;
import okhttp3.WebSocket;
import okhttp3.WebSocketListener;
import okio.ByteString;

public class MainActivity extends AppCompatActivity {

    private JarvisClient client;
    private final ExecutorService io = Executors.newCachedThreadPool();
    private final Handler ui = new Handler(Looper.getMainLooper());

    private View tabHud, tabScreen, tabPad, tabSystem, tabFiles, pairOverlay, updateBanner, updatesOverlay;
    private View topAppBar, topUtilityBar, screenToolbar, bottomNavView;
    private boolean screenFullscreen = false;
    private TextView tvConnStatus, tvTelemetry, tvActiveWin, tvHudLog, tvProcs, tvFilesCwd, tvPairError, tvUpdateInfo;
    private TextView tvSystemUpdateSummary, tvUpdateBadgePill, tvUpdateHeroTitle, tvUpdateHeroSub, tvUpdateProgress;
    private TextView tvInstalledMeta, tvServerMeta, tvReleaseNotes, tvLaptopCoreStatus;
    private TextView tvLocationStatus, tvLocationDetail, tvSecurityPosture, tvRelayStatus;
    private TextView tvVolumeLabel, tvBrightnessLabel, tvQuickControlsTitle;
    private ProgressBar pbUpdateDownload;
    private SeekBar sbVolume, sbBrightness;
    private Button btnUpdatesTop, btnUpdateAction, btnLiveTrack, btnLostMode, btnIntruderAlerts, btnLangToggle;
    private Button chipBrief, chipHealth, chipSnap, chipLocate, btnSnapScreen, btnFullscreenScreen, btnExitFullscreen;
    private boolean isTamil = false;
    private String pendingUpdateSha = "";
    private String installedApkSha = "";
    private long installedLastUpdateMs = 0L;
    private long lastUpdateCheckMs = 0L;
    private long lastAutoReconnectMs = 0L;
    private volatile boolean autoReconnecting = false;
    private volatile boolean updateAvailable = false;
    private volatile boolean updateFromRelay = false;
    private volatile boolean downloadingUpdate = false;
    private volatile boolean liveTrackActive = false;
    private volatile boolean lostModeActive = false;
    private String lastMapsUrl = "";
    private JSONArray lastAuditEvents = new JSONArray();
    private ScrollView svLog;
    private EditText etCommand, etTypeText, etAppName, etServerUrl, etPairKey;
    private CheckBox cbTrustSelfSigned;
    private ImageView ivScreen;
    private Button btnStreamToggle, btnMic;
    private ListView lvFiles;

    private WebSocket wsEvents, wsScreen, wsControl, wsPhoneAudio, wsRelay;
    private BluetoothSocket btSocket;
    private OutputStream btOut;
    private volatile boolean btConnected = false;
    private TextToSpeech tts;
    private SpeechRecognizer speechRecognizer;
    private volatile boolean voiceLoopActive = false;
    private boolean streaming = false;
    private volatile boolean micActive = false;
    private AudioRecord audioRecord;
    private float screenScale = 1.0f;
    private ScaleGestureDetector scaleDetector;

    private String currentFilesPath = "";
    private String parentFilesPath = null;
    private final List<JSONObject> fileItems = new ArrayList<>();

    private float lastPadX = 0f, lastPadY = 0f, downPadX = 0f, downPadY = 0f;
    private long padDownTime = 0L;

    private final ActivityResultLauncher<ScanOptions> qrLauncher =
            registerForActivityResult(new ScanContract(), result -> {
                if (result.getContents() != null) {
                    handleScannedQr(result.getContents());
                }
            });

    private final ActivityResultLauncher<String> micPermLauncher =
            registerForActivityResult(new ActivityResultContracts.RequestPermission(), granted -> {
                if (granted) startPhoneMic();
                else toast("Microphone permission denied.");
            });

    private final ActivityResultLauncher<Intent> speechLauncher =
            registerForActivityResult(new ActivityResultContracts.StartActivityForResult(), res -> {
                if (res.getResultCode() == RESULT_OK && res.getData() != null) {
                    ArrayList<String> matches = res.getData().getStringArrayListExtra(RecognizerIntent.EXTRA_RESULTS);
                    if (matches != null && !matches.isEmpty()) {
                        dispatchJarvisCommand(matches.get(0));
                    }
                }
            });

    private final ActivityResultLauncher<String> filePickLauncher =
            registerForActivityResult(new ActivityResultContracts.GetContent(), uri -> {
                if (uri != null) uploadSelectedUri(uri);
            });

    private final ActivityResultLauncher<String> btPermLauncher =
            registerForActivityResult(new ActivityResultContracts.RequestPermission(), granted -> {
                if (granted) showBluetoothDevicePicker();
                else toast("Bluetooth permission required for nearby control.");
            });

    private final Runnable telemetryPoller = new Runnable() {
        @Override
        public void run() {
            if (client.hasSession() && pairOverlay.getVisibility() != View.VISIBLE) {
                fetchTelemetry();
            }
            ui.postDelayed(this, 3000);
        }
    };

    private final Runnable liveTrackPoller = new Runnable() {
        @Override
        public void run() {
            if (liveTrackActive && client.hasSession()) {
                fetchLaptopLocation(true);
                ui.postDelayed(this, 10000);
            }
        }
    };

    @Override
    protected void onCreate(Bundle savedInstanceState) {
        super.onCreate(savedInstanceState);
        setContentView(R.layout.activity_main);
        View root = findViewById(R.id.rootLayout);
        ViewCompat.setOnApplyWindowInsetsListener(root, (v, windowInsets) -> {
            if (screenFullscreen) {
                v.setPadding(0, 0, 0, 0);
            } else {
                Insets bars = windowInsets.getInsets(WindowInsetsCompat.Type.systemBars() | WindowInsetsCompat.Type.displayCutout());
                v.setPadding(bars.left, bars.top, bars.right, bars.bottom);
            }
            return WindowInsetsCompat.CONSUMED;
        });
        client = new JarvisClient(this);
        isTamil = getSharedPreferences("jarvis_remote_prefs", MODE_PRIVATE).getBoolean("lang_tamil", false);

        bindViews();
        setupNavigation();
        setupPairing();
        setupUpdatesUi();
        setupHud();
        setupScreenTab();
        setupTouchpadTab();
        setupSystemTab();
        setupFilesTab();
        applyLanguage();
        computeInstalledApkInfoAsync();

        tts = new TextToSpeech(this, status -> {
            if (status == TextToSpeech.SUCCESS) {
                tts.setLanguage(isTamil ? new Locale("ta", "IN") : Locale.US);
                tts.setOnUtteranceProgressListener(new UtteranceProgressListener() {
                    @Override public void onStart(String utteranceId) {}
                    @Override public void onError(String utteranceId) {
                        if (voiceLoopActive) ui.post(() -> listenOnce());
                    }
                    @Override public void onDone(String utteranceId) {
                        if (voiceLoopActive) ui.post(() -> listenOnce());
                    }
                });
            }
        });

        if (client.hasSession()) {
            pairOverlay.setVisibility(View.GONE);
            connectSockets();
        } else if (client.hasDeviceToken() || client.hasRelay()) {
            pairOverlay.setVisibility(View.GONE);
            tryAutoReconnect(true);
        } else {
            pairOverlay.setVisibility(View.VISIBLE);
        }
        if (client.hasRelay()) {
            connectRelaySocket();
            refreshRelayStatus();
        }
        ui.post(telemetryPoller);
    }

    private void bindViews() {
        tabHud = findViewById(R.id.tabHud);
        tabScreen = findViewById(R.id.tabScreen);
        tabPad = findViewById(R.id.tabPad);
        tabSystem = findViewById(R.id.tabSystem);
        tabFiles = findViewById(R.id.tabFiles);
        pairOverlay = findViewById(R.id.pairOverlay);
        updateBanner = findViewById(R.id.updateBanner);
        updatesOverlay = findViewById(R.id.updatesOverlay);
        tvUpdateInfo = findViewById(R.id.tvUpdateInfo);
        findViewById(R.id.btnApplyUpdate).setOnClickListener(v -> openUpdatesScreen());
        updateBanner.setOnClickListener(v -> openUpdatesScreen());

        btnUpdatesTop = findViewById(R.id.btnUpdatesTop);
        btnUpdateAction = findViewById(R.id.btnUpdateAction);
        btnLiveTrack = findViewById(R.id.btnLiveTrack);
        btnLostMode = findViewById(R.id.btnLostMode);
        btnIntruderAlerts = findViewById(R.id.btnIntruderAlerts);
        btnLangToggle = findViewById(R.id.btnLangToggle);
        chipBrief = findViewById(R.id.chipBrief);
        chipHealth = findViewById(R.id.chipHealth);
        chipSnap = findViewById(R.id.chipSnap);
        chipLocate = findViewById(R.id.chipLocate);
        btnSnapScreen = findViewById(R.id.btnSnapScreen);
        btnFullscreenScreen = findViewById(R.id.btnFullscreenScreen);
        btnExitFullscreen = findViewById(R.id.btnExitFullscreen);
        topAppBar = findViewById(R.id.topAppBar);
        topUtilityBar = findViewById(R.id.topUtilityBar);
        screenToolbar = findViewById(R.id.screenToolbar);
        bottomNavView = findViewById(R.id.bottomNav);
        sbVolume = findViewById(R.id.sbVolume);
        sbBrightness = findViewById(R.id.sbBrightness);
        tvVolumeLabel = findViewById(R.id.tvVolumeLabel);
        tvBrightnessLabel = findViewById(R.id.tvBrightnessLabel);
        tvQuickControlsTitle = findViewById(R.id.tvQuickControlsTitle);
        pbUpdateDownload = findViewById(R.id.pbUpdateDownload);
        tvSystemUpdateSummary = findViewById(R.id.tvSystemUpdateSummary);
        tvUpdateBadgePill = findViewById(R.id.tvUpdateBadgePill);
        tvUpdateHeroTitle = findViewById(R.id.tvUpdateHeroTitle);
        tvUpdateHeroSub = findViewById(R.id.tvUpdateHeroSub);
        tvUpdateProgress = findViewById(R.id.tvUpdateProgress);
        tvInstalledMeta = findViewById(R.id.tvInstalledMeta);
        tvServerMeta = findViewById(R.id.tvServerMeta);
        tvReleaseNotes = findViewById(R.id.tvReleaseNotes);
        tvLaptopCoreStatus = findViewById(R.id.tvLaptopCoreStatus);
        tvLocationStatus = findViewById(R.id.tvLocationStatus);
        tvLocationDetail = findViewById(R.id.tvLocationDetail);
        tvSecurityPosture = findViewById(R.id.tvSecurityPosture);
        tvRelayStatus = findViewById(R.id.tvRelayStatus);

        tvConnStatus = findViewById(R.id.tvConnStatus);
        tvTelemetry = findViewById(R.id.tvTelemetry);
        tvActiveWin = findViewById(R.id.tvActiveWin);
        tvHudLog = findViewById(R.id.tvHudLog);
        svLog = findViewById(R.id.svLog);
        tvProcs = findViewById(R.id.tvProcs);
        tvFilesCwd = findViewById(R.id.tvFilesCwd);
        tvPairError = findViewById(R.id.tvPairError);

        etCommand = findViewById(R.id.etCommand);
        etTypeText = findViewById(R.id.etTypeText);
        etAppName = findViewById(R.id.etAppName);
        etServerUrl = findViewById(R.id.etServerUrl);
        etPairKey = findViewById(R.id.etPairKey);
        cbTrustSelfSigned = findViewById(R.id.cbTrustSelfSigned);

        ivScreen = findViewById(R.id.ivScreen);
        btnStreamToggle = findViewById(R.id.btnStreamToggle);
        btnMic = findViewById(R.id.btnMic);
        lvFiles = findViewById(R.id.lvFiles);

        if (!client.getBaseUrl().isEmpty()) {
            etServerUrl.setText(client.getBaseUrl());
        }
    }

    private void setupNavigation() {
        BottomNavigationView nav = findViewById(R.id.bottomNav);
        nav.setOnItemSelectedListener(item -> {
            tabHud.setVisibility(View.GONE);
            tabScreen.setVisibility(View.GONE);
            tabPad.setVisibility(View.GONE);
            tabSystem.setVisibility(View.GONE);
            tabFiles.setVisibility(View.GONE);

            int id = item.getItemId();
            if (id != R.id.nav_screen && screenFullscreen) {
                setScreenFullscreen(false);
            }
            if (id == R.id.nav_hud) tabHud.setVisibility(View.VISIBLE);
            else if (id == R.id.nav_screen) tabScreen.setVisibility(View.VISIBLE);
            else if (id == R.id.nav_pad) tabPad.setVisibility(View.VISIBLE);
            else if (id == R.id.nav_system) {
                tabSystem.setVisibility(View.VISIBLE);
                if (client.hasSession()) refreshSecurityPosture();
            }
            else if (id == R.id.nav_files) {
                tabFiles.setVisibility(View.VISIBLE);
                if (fileItems.isEmpty() && client.hasSession()) loadDirectory("");
            }
            return true;
        });

        btnLangToggle.setOnClickListener(v -> {
            isTamil = !isTamil;
            getSharedPreferences("jarvis_remote_prefs", MODE_PRIVATE)
                    .edit().putBoolean("lang_tamil", isTamil).apply();
            if (tts != null) tts.setLanguage(isTamil ? new Locale("ta", "IN") : Locale.US);
            applyLanguage();
            toast(isTamil ? "தமிழ் மொழி இயக்கப்பட்டது" : "English language active");
        });

        chipBrief.setOnClickListener(v -> dispatchJarvisCommand(
                isTamil ? "இன்றைய காலை சுருக்கம் மற்றும் வானிலை சொல்லு" : "Give me my morning brief and weather"
        ));
        chipHealth.setOnClickListener(v -> dispatchJarvisCommand(
                isTamil ? "லேப்டாப் சிஸ்டம் ஹெல்த் மற்றும் பேட்டரி நிலை சொல்லு" : "Check laptop system health and battery status"
        ));
        chipSnap.setOnClickListener(v -> captureAndSaveScreenshot());
        chipLocate.setOnClickListener(v -> fetchLaptopLocation(true));
        btnSnapScreen.setOnClickListener(v -> captureAndSaveScreenshot());
        btnFullscreenScreen.setOnClickListener(v -> setScreenFullscreen(!screenFullscreen));
        btnExitFullscreen.setOnClickListener(v -> setScreenFullscreen(false));

        findViewById(R.id.btnPairToggle).setOnClickListener(v -> {
            pairOverlay.setVisibility(
                    pairOverlay.getVisibility() == View.VISIBLE ? View.GONE : View.VISIBLE
            );
        });

        findViewById(R.id.btnBtToggle).setOnClickListener(v -> {
            if (btConnected) {
                disconnectBluetooth();
                return;
            }
            if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.S
                    && ContextCompat.checkSelfPermission(this, Manifest.permission.BLUETOOTH_CONNECT)
                    != PackageManager.PERMISSION_GRANTED) {
                btPermLauncher.launch(Manifest.permission.BLUETOOTH_CONNECT);
            } else {
                showBluetoothDevicePicker();
            }
        });
    }

    private void setupPairing() {
        findViewById(R.id.btnConnect).setOnClickListener(v -> {
            String url = etServerUrl.getText().toString().trim();
            String key = etPairKey.getText().toString().trim();
            connectWithCredentials(url, key, cbTrustSelfSigned.isChecked());
        });

        findViewById(R.id.btnScanQr).setOnClickListener(v -> {
            ScanOptions opts = new ScanOptions();
            opts.setPrompt("Scan JARVIS Remote QR Code");
            opts.setBeepEnabled(true);
            opts.setOrientationLocked(false);
            qrLauncher.launch(opts);
        });
    }

    private void handleScannedQr(String raw) {
        try {
            Uri uri = Uri.parse(raw.trim());
            if (uri.getScheme() != null && uri.getHost() != null) {
                int port = uri.getPort();
                String base = uri.getScheme() + "://" + uri.getHost() + (port > 0 ? ":" + port : "");
                String key = uri.getQueryParameter("key");
                if (key == null) key = uri.getQueryParameter("k");
                if (key == null) key = uri.getQueryParameter("pin");
                etServerUrl.setText(base);
                if (key != null && !key.isEmpty()) {
                    etPairKey.setText(key);
                    connectWithCredentials(base, key, cbTrustSelfSigned.isChecked());
                    return;
                }
            }
            tvPairError.setText("QR scanned. Enter pairing key and tap Connect.");
        } catch (Exception e) {
            tvPairError.setText("Invalid QR code: " + e.getMessage());
        }
    }

    private void connectWithCredentials(String url, String key, boolean trust) {
        if (url.isEmpty() || key.isEmpty()) {
            tvPairError.setText("Enter both Server URL and Pairing Key.");
            return;
        }
        tvPairError.setText("Connecting securely...");
        io.execute(() -> {
            try {
                client.pair(url, key, trust);
                ui.post(() -> {
                    tvPairError.setText("");
                    pairOverlay.setVisibility(View.GONE);
                    appendLog("[SYS] Paired & connected securely.");
                    connectSockets();
                    fetchTelemetry();
                    checkForAppUpdate(true);
                });
            } catch (Exception e) {
                if (client.hasRelay()) {
                    try {
                        JSONObject res = client.relayGetJson("/api/relay/status");
                        JSONObject lap = res.optJSONObject("laptop");
                        if (lap != null && lap.optBoolean("online", false)) {
                            ui.post(() -> {
                                tvPairError.setText("");
                                pairOverlay.setVisibility(View.GONE);
                                tvConnStatus.setText("CLOUD ONLINE");
                                tvConnStatus.setTextColor(getColor(R.color.green_ok));
                                appendLog("[SYS] LAN unreachable; connected via Render Cloud Relay.");
                                connectRelaySocket();
                                refreshRelayStatus();
                                checkForAppUpdate(true);
                            });
                            return;
                        }
                    } catch (Exception ignored) {}
                }
                ui.post(() -> tvPairError.setText("Failed: " + e.getMessage()));
            }
        });
    }

    private void setupHud() {
        findViewById(R.id.btnSendCmd).setOnClickListener(v -> {
            String cmd = etCommand.getText().toString().trim();
            if (cmd.isEmpty()) return;
            etCommand.setText("");
            dispatchJarvisCommand(cmd);
        });

        btnMic.setOnClickListener(v -> {
            if (voiceLoopActive) {
                stopPhoneMic();
            } else if (ContextCompat.checkSelfPermission(this, Manifest.permission.RECORD_AUDIO)
                    == PackageManager.PERMISSION_GRANTED) {
                startPhoneMic();
            } else {
                micPermLauncher.launch(Manifest.permission.RECORD_AUDIO);
            }
        });

        findViewById(R.id.btnAgyBuild).setOnClickListener(v -> showAgyBuildDialog());
    }

    private void dispatchJarvisCommand(String cmd) {
        appendLog("YOU: " + cmd);
        if (btConnected && btOut != null) {
            io.execute(() -> {
                try {
                    String line = new JSONObject().put("type", "command").put("text", cmd).toString() + "\n";
                    btOut.write(line.getBytes("UTF-8"));
                    btOut.flush();
                } catch (Exception e) {
                    ui.post(() -> appendLog("[BT ERR] " + e.getMessage()));
                }
            });
            return;
        }
        io.execute(() -> {
            try {
                JSONObject res;
                if (!client.hasSession() && client.hasRelay()) {
                    res = executeRelayCommandAndWait("JARVIS_CHAT", new JSONObject().put("text", cmd), 25000);
                } else {
                    try {
                        res = client.postJson("/api/remote/chat", new JSONObject().put("text", cmd));
                    } catch (Exception chatErr) {
                        if (String.valueOf(chatErr.getMessage()).contains("404")) {
                            // Fallback if laptop is running an older Jarvis instance (needs restart for /api/remote/chat)
                            client.postJson("/api/command", new JSONObject().put("text", cmd));
                            ui.post(() -> {
                                appendLog("[SYS] Sent via /api/command (restart Jarvis on laptop for direct mobile voice replies).");
                                if (voiceLoopActive) listenOnce();
                            });
                            return;
                        }
                        if (client.hasRelay()) {
                            res = executeRelayCommandAndWait("JARVIS_CHAT", new JSONObject().put("text", cmd), 25000);
                        } else {
                            throw chatErr;
                        }
                    }
                }
                String reply = res.optString("reply", "");
                if (!reply.isEmpty()) {
                    ui.post(() -> {
                        appendLog("JARVIS: " + reply);
                        speakReply(reply);
                    });
                } else if (voiceLoopActive) {
                    ui.post(this::listenOnce);
                }
            } catch (Exception e) {
                ui.post(() -> {
                    appendLog("[ERR] " + e.getMessage());
                    if (voiceLoopActive) listenOnce();
                });
            }
        });
    }

    private void speakReply(String text) {
        if (tts != null && text != null && !text.isEmpty()) {
            tts.speak(text, TextToSpeech.QUEUE_FLUSH, null, "jarvis_" + System.currentTimeMillis());
        } else if (voiceLoopActive) {
            ui.postDelayed(this::listenOnce, 300);
        }
    }

    @SuppressLint("MissingPermission")
    private void showBluetoothDevicePicker() {
        BluetoothAdapter adapter = BluetoothAdapter.getDefaultAdapter();
        if (adapter == null || !adapter.isEnabled()) {
            toast("Enable Bluetooth on your phone first.");
            return;
        }
        Set<BluetoothDevice> bonded = adapter.getBondedDevices();
        if (bonded == null || bonded.isEmpty()) {
            toast("Pair your laptop in Android Bluetooth settings first.");
            return;
        }
        List<BluetoothDevice> devs = new ArrayList<>(bonded);
        String[] names = new String[devs.size()];
        for (int i = 0; i < devs.size(); i++) {
            String n = devs.get(i).getName();
            names[i] = (n != null ? n : "Device") + " (" + devs.get(i).getAddress() + ")";
        }
        new AlertDialog.Builder(this)
                .setTitle("Connect Nearby Laptop (Bluetooth)")
                .setItems(names, (d, which) -> connectBluetoothDevice(devs.get(which)))
                .setNegativeButton("Cancel", null)
                .show();
    }

    @SuppressLint("MissingPermission")
    private void connectBluetoothDevice(BluetoothDevice device) {
        toast("Connecting via Bluetooth...");
        io.execute(() -> {
            try {
                Method m = device.getClass().getMethod("createRfcommSocket", int.class);
                btSocket = (BluetoothSocket) m.invoke(device, 4);
                btSocket.connect();
                btOut = btSocket.getOutputStream();
                String auth = new JSONObject().put("auth", client.getToken()).toString() + "\n";
                btOut.write(auth.getBytes("UTF-8"));
                btOut.flush();
                btConnected = true;
                ui.post(() -> {
                    Button b = findViewById(R.id.btnBtToggle);
                    b.setText("BT ON");
                    b.setTextColor(getColor(R.color.green_ok));
                    appendLog("[BT] Connected to " + device.getName() + " over Bluetooth.");
                });
            } catch (Exception e) {
                disconnectBluetooth();
                toast("Bluetooth connect failed: " + e.getMessage());
            }
        });
    }

    private void disconnectBluetooth() {
        btConnected = false;
        try { if (btOut != null) btOut.close(); } catch (Exception ignored) {}
        try { if (btSocket != null) btSocket.close(); } catch (Exception ignored) {}
        btOut = null;
        btSocket = null;
        ui.post(() -> {
            Button b = findViewById(R.id.btnBtToggle);
            b.setText("BT");
            b.setTextColor(getColor(R.color.text_muted));
        });
    }

    private void showAgyBuildDialog() {
        if (!client.hasSession()) {
            toast("Pair with your laptop first.");
            return;
        }
        io.execute(() -> {
            JSONArray jobs = new JSONArray();
            try {
                jobs = client.getJson("/api/remote/builds").optJSONArray("jobs");
                if (jobs == null) jobs = new JSONArray();
            } catch (Exception ignored) {}
            final JSONArray finalJobs = jobs;
            ui.post(() -> {
                List<String> titles = new ArrayList<>();
                titles.add("+ New Antigravity Project / Feature");
                for (int i = 0; i < finalJobs.length(); i++) {
                    JSONObject j = finalJobs.optJSONObject(i);
                    if (j != null) {
                        titles.add("[" + j.optString("status", "?").toUpperCase() + "] "
                                + j.optString("instruction", "").replace("\n", " "));
                    }
                }
                new AlertDialog.Builder(this)
                        .setTitle("Antigravity Project Work")
                        .setItems(titles.toArray(new String[0]), (d, which) -> {
                            if (which == 0) openAgyEditorDialog(null);
                            else openAgyEditorDialog(finalJobs.optJSONObject(which - 1));
                        })
                        .setNegativeButton("Close", null)
                        .show();
            });
        });
    }

    private void openAgyEditorDialog(JSONObject existingJob) {
        boolean isEdit = existingJob != null;
        String jobId = isEdit ? existingJob.optString("job_id", "") : "";

        LinearLayout box = new LinearLayout(this);
        box.setOrientation(LinearLayout.VERTICAL);
        box.setPadding(36, 16, 36, 8);

        CheckBox cbNewProj = new CheckBox(this);
        cbNewProj.setText("Build a brand-new project (unchecked = Add feature)");
        if (isEdit) {
            cbNewProj.setChecked("build_project".equals(existingJob.optString("action")));
            cbNewProj.setEnabled(false);
        }
        EditText etInstr = new EditText(this);
        etInstr.setHint("Feature or project instruction...");
        if (isEdit) etInstr.setText(existingJob.optString("instruction", ""));

        EditText etPath = new EditText(this);
        etPath.setHint("Project path (optional; auto-detected if blank)");
        if (isEdit) etPath.setText(existingJob.optString("workspace", ""));

        CheckBox cbPush = new CheckBox(this);
        cbPush.setText("Commit & push to GitHub when done");
        if (isEdit) cbPush.setChecked(existingJob.optBoolean("push_to_github", false));

        EditText etPin = new EditText(this);
        etPin.setHint("Remote Security PIN (if set)");

        box.addView(cbNewProj);
        box.addView(etInstr);
        box.addView(etPath);
        box.addView(cbPush);
        box.addView(etPin);

        AlertDialog.Builder dlg = new AlertDialog.Builder(this)
                .setTitle(isEdit ? "Edit Job " + jobId : "New Antigravity Work")
                .setView(box)
                .setPositiveButton(isEdit ? "Save & Re-run" : "Run", (d, w) ->
                        submitAgyDialog(isEdit, jobId, true, cbNewProj, etInstr, etPath, cbPush, etPin))
                .setNegativeButton("Cancel", null);
        if (isEdit) {
            dlg.setNeutralButton("Save Only", (d, w) ->
                    submitAgyDialog(true, jobId, false, cbNewProj, etInstr, etPath, cbPush, etPin));
        }
        dlg.show();
    }

    private void submitAgyDialog(
            boolean isEdit, String jobId, boolean rerun,
            CheckBox cbNewProj, EditText etInstr, EditText etPath, CheckBox cbPush, EditText etPin) {
        String instr = etInstr.getText().toString().trim();
        if (instr.isEmpty()) {
            toast("Enter an instruction.");
            return;
        }
        String action = cbNewProj.isChecked() ? "build_project" : "add_feature";
        String path = etPath.getText().toString().trim();
        boolean push = cbPush.isChecked();
        String pin = etPin.getText().toString().trim();

        Runnable dispatch = () -> io.execute(() -> {
            try {
                if (isEdit) {
                    client.postJson("/api/remote/build/" + Uri.encode(jobId) + "/edit", new JSONObject()
                            .put("instruction", instr)
                            .put("project_path", path)
                            .put("push_to_github", push)
                            .put("rerun", rerun)
                            .put("confirm", true)
                            .put("pin", pin));
                    ui.post(() -> appendLog("[AGY] " + (rerun ? "Re-running " : "Updated ") + jobId));
                } else {
                    JSONObject res = client.postJson("/api/remote/build", new JSONObject()
                            .put("action", action)
                            .put("instruction", instr)
                            .put("project_path", path)
                            .put("push_to_github", push)
                            .put("confirm", true)
                            .put("pin", pin));
                    ui.post(() -> appendLog("[AGY] Started " + res.optString("job_id")
                            + " in " + res.optString("workspace")));
                }
            } catch (Exception e) {
                ui.post(() -> appendLog("[AGY ERR] " + e.getMessage()));
            }
        });

        BiometricManager bm = BiometricManager.from(this);
        if (bm.canAuthenticate(BiometricManager.Authenticators.BIOMETRIC_WEAK | BiometricManager.Authenticators.DEVICE_CREDENTIAL)
                == BiometricManager.BIOMETRIC_SUCCESS) {
            BiometricPrompt prompt = new BiometricPrompt(this, ContextCompat.getMainExecutor(this),
                    new BiometricPrompt.AuthenticationCallback() {
                        @Override
                        public void onAuthenticationSucceeded(@NonNull BiometricPrompt.AuthenticationResult result) {
                            dispatch.run();
                        }
                    });
            prompt.authenticate(new BiometricPrompt.PromptInfo.Builder()
                    .setTitle("Authorize Antigravity Work")
                    .setSubtitle(push ? "Build + GitHub Push" : "Autonomous Build")
                    .setAllowedAuthenticators(BiometricManager.Authenticators.BIOMETRIC_WEAK | BiometricManager.Authenticators.DEVICE_CREDENTIAL)
                    .build());
        } else {
            dispatch.run();
        }
    }

    private void startPhoneMic() {
        if (!client.hasSession() && !client.hasRelay() && !btConnected) {
            toast("Pair with your laptop first.");
            return;
        }
        if (!SpeechRecognizer.isRecognitionAvailable(this)) {
            toast("Speech recognition unavailable on this phone.");
            return;
        }
        voiceLoopActive = true;
        micActive = true;
        btnMic.setText("LISTENING");
        btnMic.setBackgroundTintList(ContextCompat.getColorStateList(this, R.color.red_danger));
        if (tts != null) tts.stop();
        listenOnce();
    }

    private void listenOnce() {
        if (!voiceLoopActive) return;
        if (speechRecognizer != null) {
            speechRecognizer.destroy();
        }
        speechRecognizer = SpeechRecognizer.createSpeechRecognizer(this);
        speechRecognizer.setRecognitionListener(new RecognitionListener() {
            @Override public void onReadyForSpeech(Bundle params) {
                btnMic.setText("LISTENING");
            }
            @Override public void onBeginningOfSpeech() {}
            @Override public void onRmsChanged(float rmsdB) {}
            @Override public void onBufferReceived(byte[] buffer) {}
            @Override public void onEndOfSpeech() {
                if (voiceLoopActive) btnMic.setText("THINKING");
            }
            @Override public void onError(int error) {
                if (!voiceLoopActive) return;
                if (error == SpeechRecognizer.ERROR_NO_MATCH || error == SpeechRecognizer.ERROR_SPEECH_TIMEOUT) {
                    ui.postDelayed(() -> listenOnce(), 350);
                } else {
                    stopPhoneMic();
                    toast("Mic stopped (code " + error + ")");
                }
            }
            @Override public void onResults(Bundle results) {
                ArrayList<String> matches = results.getStringArrayList(SpeechRecognizer.RESULTS_RECOGNITION);
                if (matches != null && !matches.isEmpty()) {
                    dispatchJarvisCommand(matches.get(0));
                } else if (voiceLoopActive) {
                    listenOnce();
                }
            }
            @Override public void onPartialResults(Bundle partialResults) {}
            @Override public void onEvent(int eventType, Bundle params) {}
        });
        Intent intent = new Intent(RecognizerIntent.ACTION_RECOGNIZE_SPEECH);
        intent.putExtra(RecognizerIntent.EXTRA_LANGUAGE_MODEL, RecognizerIntent.LANGUAGE_MODEL_FREE_FORM);
        intent.putExtra(RecognizerIntent.EXTRA_LANGUAGE, isTamil ? "ta-IN" : "en-US");
        intent.putExtra(RecognizerIntent.EXTRA_MAX_RESULTS, 1);
        speechRecognizer.startListening(intent);
    }

    private void stopPhoneMic() {
        voiceLoopActive = false;
        micActive = false;
        btnMic.setText("MIC");
        btnMic.setBackgroundTintList(ContextCompat.getColorStateList(this, R.color.bg_surface));
        if (speechRecognizer != null) {
            try { speechRecognizer.destroy(); } catch (Exception ignored) {}
            speechRecognizer = null;
        }
        if (tts != null) {
            try { tts.stop(); } catch (Exception ignored) {}
        }
    }

    @SuppressLint("ClickableViewAccessibility")
    private void setupScreenTab() {
        btnStreamToggle.setOnClickListener(v -> {
            if (streaming) stopScreenStream();
            else startScreenStream();
        });

        findViewById(R.id.btnResetZoom).setOnClickListener(v -> {
            screenScale = 1.0f;
            ivScreen.setScaleX(1.0f);
            ivScreen.setScaleY(1.0f);
        });

        scaleDetector = new ScaleGestureDetector(this, new ScaleGestureDetector.SimpleOnScaleGestureListener() {
            @Override
            public boolean onScale(@NonNull ScaleGestureDetector detector) {
                screenScale = Math.max(1.0f, Math.min(4.0f, screenScale * detector.getScaleFactor()));
                ivScreen.setScaleX(screenScale);
                ivScreen.setScaleY(screenScale);
                return true;
            }
        });

        ivScreen.setOnTouchListener((v, ev) -> {
            scaleDetector.onTouchEvent(ev);
            if (!scaleDetector.isInProgress()
                    && ev.getAction() == MotionEvent.ACTION_UP
                    && ev.getPointerCount() == 1
                    && ivScreen.getWidth() > 0 && ivScreen.getHeight() > 0) {
                float nx = Math.max(0f, Math.min(1f, ev.getX() / ivScreen.getWidth()));
                float ny = Math.max(0f, Math.min(1f, ev.getY() / ivScreen.getHeight()));
                sendControl(new JSONObject() {{
                    try {
                        put("kind", "click");
                        put("button", "left");
                        put("nx", nx);
                        put("ny", ny);
                    } catch (Exception ignored) {}
                }});
            }
            return true;
        });
    }

    @SuppressLint("ClickableViewAccessibility")
    private void setupTouchpadTab() {
        View pad = findViewById(R.id.tvTouchpad);
        pad.setOnTouchListener((v, ev) -> {
            switch (ev.getActionMasked()) {
                case MotionEvent.ACTION_DOWN:
                    lastPadX = downPadX = ev.getX();
                    lastPadY = downPadY = ev.getY();
                    padDownTime = System.currentTimeMillis();
                    return true;
                case MotionEvent.ACTION_MOVE:
                    float dx = (ev.getX() - lastPadX) * 1.6f;
                    float dy = (ev.getY() - lastPadY) * 1.6f;
                    lastPadX = ev.getX();
                    lastPadY = ev.getY();
                    if (Math.abs(dx) >= 1f || Math.abs(dy) >= 1f) {
                        sendControlFast("move_rel", (int) dx, (int) dy);
                    }
                    return true;
                case MotionEvent.ACTION_UP:
                    float moved = Math.abs(ev.getX() - downPadX) + Math.abs(ev.getY() - downPadY);
                    if (moved < 12f && (System.currentTimeMillis() - padDownTime) < 250) {
                        sendInputJson("{\"kind\":\"click\",\"button\":\"left\"}");
                    }
                    return true;
            }
            return false;
        });

        findViewById(R.id.btnLeftClick).setOnClickListener(v -> sendInputJson("{\"kind\":\"click\",\"button\":\"left\"}"));
        findViewById(R.id.btnRightClick).setOnClickListener(v -> sendInputJson("{\"kind\":\"click\",\"button\":\"right\"}"));
        findViewById(R.id.btnScrollUp).setOnClickListener(v -> sendInputJson("{\"kind\":\"scroll\",\"dy\":350}"));
        findViewById(R.id.btnScrollDn).setOnClickListener(v -> sendInputJson("{\"kind\":\"scroll\",\"dy\":-350}"));
        findViewById(R.id.btnVolDown).setOnClickListener(v -> sendInputJson("{\"kind\":\"media\",\"action\":\"vol_down\"}"));
        findViewById(R.id.btnVolUp).setOnClickListener(v -> sendInputJson("{\"kind\":\"media\",\"action\":\"vol_up\"}"));
        findViewById(R.id.btnMute).setOnClickListener(v -> sendInputJson("{\"kind\":\"media\",\"action\":\"mute\"}"));
        findViewById(R.id.btnPlayPause).setOnClickListener(v -> sendInputJson("{\"kind\":\"media\",\"action\":\"play_pause\"}"));
        findViewById(R.id.btnAltTab).setOnClickListener(v -> sendInputJson("{\"kind\":\"hotkey\",\"keys\":[\"alt\",\"tab\"]}"));
        findViewById(R.id.btnWinD).setOnClickListener(v -> sendInputJson("{\"kind\":\"hotkey\",\"keys\":[\"win\",\"d\"]}"));

        findViewById(R.id.btnSendType).setOnClickListener(v -> {
            String txt = etTypeText.getText().toString();
            if (txt.isEmpty()) return;
            etTypeText.setText("");
            io.execute(() -> {
                try {
                    client.postJson("/api/remote/input", new JSONObject().put("kind", "type_text").put("text", txt));
                } catch (Exception e) {
                    toast("Type failed: " + e.getMessage());
                }
            });
        });
    }

    private void setupSystemTab() {
        findViewById(R.id.btnOpenUpdates).setOnClickListener(v -> openUpdatesScreen());
        findViewById(R.id.btnFindLocation).setOnClickListener(v -> fetchLaptopLocation(true));
        btnLiveTrack.setOnClickListener(v -> toggleLiveTrack());
        findViewById(R.id.btnOpenMaps).setOnClickListener(v -> {
            if (lastMapsUrl == null || lastMapsUrl.isEmpty()) {
                toast("Tap Find Location first.");
                return;
            }
            startActivity(new Intent(Intent.ACTION_VIEW, Uri.parse(lastMapsUrl)));
        });
        findViewById(R.id.btnRingAlarm).setOnClickListener(v -> runAlarmWithBiometric(true));
        findViewById(R.id.btnStopAlarm).setOnClickListener(v -> triggerAlarm(false));
        findViewById(R.id.btnRefreshSecurity).setOnClickListener(v -> refreshSecurityPosture());
        findViewById(R.id.btnViewAudit).setOnClickListener(v -> showAuditDialog());
        btnLostMode.setOnClickListener(v -> runWithBiometric(
                isTamil ? "தொலைந்த நிலை பாதுகாப்பு" : "Lost Mode Gate",
                isTamil ? "Lost Mode மாற்ற சரிபார்க்கவும்" : "Authenticate to toggle Laptop Lost Mode",
                this::toggleLostMode
        ));
        btnIntruderAlerts.setOnClickListener(v -> showIntruderAlertsDialog());
        findViewById(R.id.btnAlertChannels).setOnClickListener(v -> runWithBiometric(
                isTamil ? "அலர்ட் சேனல்கள்" : "Alert Channels Gate",
                isTamil ? "WhatsApp / Telegram அமைப்புகளை மாற்ற சரிபார்க்கவும்" : "Authenticate to edit WhatsApp / Telegram alerts",
                this::showAlertChannelsDialog
        ));
        findViewById(R.id.btnTestIntruder).setOnClickListener(v -> triggerIntruderTest());
        findViewById(R.id.btnWifiGuard).setOnClickListener(v -> runWithBiometric(
                isTamil ? "Wi-Fi & பேட்டரி பாதுகாப்பு" : "Wi-Fi & Battery Guard",
                isTamil ? "பாதுகாப்பு அமைப்புகளை மாற்ற சரிபார்க்கவும்" : "Authenticate to configure Wi-Fi & Battery Guard",
                this::showWifiGuardDialog
        ));
        findViewById(R.id.btnWebcamSnap).setOnClickListener(v -> runWithBiometric(
                isTamil ? "லேப்டாப் கேமரா படம்" : "Live Webcam Snap",
                isTamil ? "கேமரா படம் எடுக்க சரிபார்க்கவும்" : "Authenticate to capture live laptop webcam",
                this::captureWebcamSnap
        ));
        findViewById(R.id.btnRefreshRelay).setOnClickListener(v -> manualRefreshRelayStatus());
        findViewById(R.id.btnConfigRelay).setOnClickListener(v -> runWithBiometric(
                isTamil ? "கிளவுட் ரிலே அமைப்பு" : "Cloud Relay Gate",
                isTamil ? "Render Relay அமைப்பை மாற்ற சரிபார்க்கவும்" : "Authenticate to configure Render Cloud Relay",
                this::showRelayConfigDialog
        ));
        findViewById(R.id.btnStartJarvisCloud).setOnClickListener(v -> runWithBiometric(
                isTamil ? "ஜார்விஸ் தொடக்கம்" : "Remote Start Gate",
                isTamil ? "லேப்டாப்பில் ஜார்விஸ் தொடங்க சரிபார்க்கவும்" : "Authenticate to start JARVIS on laptop",
                this::showStartJarvisModeDialog
        ));
        findViewById(R.id.btnQueueCloudCmd).setOnClickListener(v -> runWithBiometric(
                isTamil ? "கிளவுட் கட்டளை" : "Cloud Command Gate",
                isTamil ? "கட்டளை அனுப்ப சரிபார்க்கவும்" : "Authenticate to queue remote laptop command",
                this::showQueueCloudCommandDialog
        ));

        sbVolume.setOnSeekBarChangeListener(new SeekBar.OnSeekBarChangeListener() {
            @Override public void onProgressChanged(SeekBar seekBar, int progress, boolean fromUser) {
                tvVolumeLabel.setText((isTamil ? "ஒலி அளவு: " : "Volume: ") + progress + "%");
            }
            @Override public void onStartTrackingTouch(SeekBar seekBar) {}
            @Override public void onStopTrackingTouch(SeekBar seekBar) {
                int lvl = seekBar.getProgress();
                io.execute(() -> {
                    try {
                        client.postJson("/api/remote/system", new JSONObject().put("action", "set_volume").put("level", lvl));
                    } catch (Exception ignored) {}
                });
            }
        });

        sbBrightness.setOnSeekBarChangeListener(new SeekBar.OnSeekBarChangeListener() {
            @Override public void onProgressChanged(SeekBar seekBar, int progress, boolean fromUser) {
                tvBrightnessLabel.setText((isTamil ? "திரை வெளிச்சம்: " : "Brightness: ") + progress + "%");
            }
            @Override public void onStartTrackingTouch(SeekBar seekBar) {}
            @Override public void onStopTrackingTouch(SeekBar seekBar) {
                int lvl = seekBar.getProgress();
                io.execute(() -> {
                    try {
                        client.postJson("/api/remote/system", new JSONObject().put("action", "set_brightness").put("level", lvl));
                    } catch (Exception ignored) {}
                });
            }
        });

        findViewById(R.id.btnSmartLights).setOnClickListener(v -> toggleSmartDevice("lights"));
        findViewById(R.id.btnSmartGeyser).setOnClickListener(v -> toggleSmartDevice("geyser"));
        findViewById(R.id.btnSmartAc).setOnClickListener(v -> toggleSmartDevice("ac"));
        findViewById(R.id.btnSmartTv).setOnClickListener(v -> toggleSmartDevice("projector"));
        findViewById(R.id.btnSmartScan).setOnClickListener(v -> scanSmartDevices());
        findViewById(R.id.btnSmartAdd).setOnClickListener(v -> showAddSmartDeviceDialog());

        findViewById(R.id.btnLaunchApp).setOnClickListener(v -> {
            String app = etAppName.getText().toString().trim();
            if (app.isEmpty()) return;
            io.execute(() -> {
                try {
                    JSONObject res = client.postJson("/api/remote/system",
                            new JSONObject().put("action", "open_app").put("app_name", app));
                    toast(res.optString("result", "Launched " + app));
                } catch (Exception e) {
                    toast("Error: " + e.getMessage());
                }
            });
        });

        findViewById(R.id.btnClipGet).setOnClickListener(v -> io.execute(() -> {
            try {
                JSONObject res = client.postJson("/api/remote/system", new JSONObject().put("action", "clipboard_get"));
                String txt = res.optString("text", "");
                ui.post(() -> {
                    ClipboardManager cm = (ClipboardManager) getSystemService(Context.CLIPBOARD_SERVICE);
                    if (cm != null) cm.setPrimaryClip(ClipData.newPlainText("JARVIS", txt));
                    toast("Copied laptop clipboard (" + txt.length() + " chars)");
                });
            } catch (Exception e) {
                toast("Clipboard error: " + e.getMessage());
            }
        }));

        findViewById(R.id.btnClipPush).setOnClickListener(v -> {
            ClipboardManager cm = (ClipboardManager) getSystemService(Context.CLIPBOARD_SERVICE);
            if (cm == null || !cm.hasPrimaryClip() || cm.getPrimaryClip().getItemCount() == 0) {
                toast("Phone clipboard is empty");
                return;
            }
            CharSequence cs = cm.getPrimaryClip().getItemAt(0).coerceToText(this);
            String txt = cs != null ? cs.toString() : "";
            io.execute(() -> {
                try {
                    client.postJson("/api/remote/system", new JSONObject().put("action", "clipboard_set").put("text", txt));
                    toast("Pushed clipboard to laptop");
                } catch (Exception e) {
                    toast("Error: " + e.getMessage());
                }
            });
        });

        findViewById(R.id.btnLock).setOnClickListener(v -> runSecuredSystemAction("lock", false));
        findViewById(R.id.btnSleep).setOnClickListener(v -> runSecuredSystemAction("sleep", true));
        findViewById(R.id.btnRestart).setOnClickListener(v -> runSecuredSystemAction("restart", true));
        findViewById(R.id.btnShutdown).setOnClickListener(v -> runSecuredSystemAction("shutdown", true));
        findViewById(R.id.btnSetPin).setOnClickListener(v -> runWithBiometric(
                isTamil ? "பாதுகாப்பு PIN மாற்றம்" : "Security PIN Gate",
                isTamil ? "PIN மாற்ற கைரேகை/PIN சரிபார்க்கவும்" : "Authenticate to change laptop Security PIN",
                this::showSetPinDialog
        ));

        findViewById(R.id.btnRefreshProcs).setOnClickListener(v -> io.execute(() -> {
            try {
                JSONObject res = client.postJson("/api/remote/system", new JSONObject().put("action", "apps_list"));
                JSONArray arr = res.optJSONArray("processes");
                StringBuilder sb = new StringBuilder();
                if (arr != null) {
                    for (int i = 0; i < arr.length(); i++) {
                        JSONObject p = arr.getJSONObject(i);
                        sb.append(String.format("%-6d %-22s %5.1f%%\n",
                                p.optInt("pid"), p.optString("name"), p.optDouble("mem_pct")));
                    }
                }
                ui.post(() -> tvProcs.setText(sb.length() > 0 ? sb.toString() : "No processes."));
            } catch (Exception e) {
                toast("Error: " + e.getMessage());
            }
        }));
    }

    private void showSetPinDialog() {
        LinearLayout box = new LinearLayout(this);
        box.setOrientation(LinearLayout.VERTICAL);
        box.setPadding(36, 16, 36, 8);
        EditText curPin = new EditText(this);
        curPin.setHint("Current PIN (blank if first time)");
        EditText newPin = new EditText(this);
        newPin.setHint("New 4-8 digit Security PIN");
        box.addView(curPin);
        box.addView(newPin);
        new AlertDialog.Builder(this)
                .setTitle("Remote Security PIN")
                .setView(box)
                .setPositiveButton("Save", (d, w) -> io.execute(() -> {
                    try {
                        client.postJson("/api/remote/security", new JSONObject()
                                .put("current_pin", curPin.getText().toString().trim())
                                .put("new_pin", newPin.getText().toString().trim()));
                        toast("Security PIN updated!");
                    } catch (Exception e) {
                        toast("PIN update failed: " + e.getMessage());
                    }
                }))
                .setNegativeButton("Cancel", null)
                .show();
    }

    private void runWithBiometric(String title, String subtitle, Runnable onSuccess) {
        BiometricManager bm = BiometricManager.from(this);
        int canAuth = bm.canAuthenticate(BiometricManager.Authenticators.BIOMETRIC_WEAK | BiometricManager.Authenticators.DEVICE_CREDENTIAL);
        if (canAuth == BiometricManager.BIOMETRIC_SUCCESS) {
            BiometricPrompt prompt = new BiometricPrompt(this, ContextCompat.getMainExecutor(this),
                    new BiometricPrompt.AuthenticationCallback() {
                        @Override
                        public void onAuthenticationSucceeded(@NonNull BiometricPrompt.AuthenticationResult result) {
                            onSuccess.run();
                        }

                        @Override
                        public void onAuthenticationError(int errorCode, @NonNull CharSequence errString) {
                            toast((isTamil ? "சரிபார்ப்பு ரத்து: " : "Auth cancelled: ") + errString);
                        }
                    });
            BiometricPrompt.PromptInfo info = new BiometricPrompt.PromptInfo.Builder()
                    .setTitle(title)
                    .setSubtitle(subtitle)
                    .setAllowedAuthenticators(BiometricManager.Authenticators.BIOMETRIC_WEAK | BiometricManager.Authenticators.DEVICE_CREDENTIAL)
                    .build();
            prompt.authenticate(info);
        } else {
            onSuccess.run();
        }
    }

    private void runSecuredSystemAction(String action, boolean needsPinOrConfirm) {
        Runnable execute = () -> {
            if (!needsPinOrConfirm) {
                sendSystemAction(action, "");
                return;
            }
            EditText pinInput = new EditText(this);
            pinInput.setHint("Security PIN (leave blank if not set)");
            new AlertDialog.Builder(this)
                    .setTitle("Confirm " + action.toUpperCase())
                    .setMessage("Are you sure you want to " + action + " your laptop?")
                    .setView(pinInput)
                    .setPositiveButton("Confirm", (d, w) -> sendSystemAction(action, pinInput.getText().toString().trim()))
                    .setNegativeButton("Cancel", null)
                    .show();
        };
        runWithBiometric(
                isTamil ? "ஜார்விஸ் பாதுகாப்பு" : "JARVIS Security Gate",
                (isTamil ? "தொடர உறுதிப்படுத்தவும்: " : "Authenticate to ") + action + " laptop",
                execute
        );
    }

    private void sendSystemAction(String action, String pin) {
        io.execute(() -> {
            try {
                JSONObject res = client.postJson("/api/remote/system",
                        new JSONObject().put("action", action).put("confirm", true).put("pin", pin));
                toast(action + ": " + res.optString("status", "ok"));
            } catch (Exception e) {
                toast("Blocked: " + e.getMessage());
            }
        });
    }

    private void setupFilesTab() {
        findViewById(R.id.btnFilesUp).setOnClickListener(v -> {
            if (parentFilesPath != null) loadDirectory(parentFilesPath);
        });

        findViewById(R.id.btnUploadFile).setOnClickListener(v -> {
            if (!client.hasSession()) {
                toast("Pair with your laptop first.");
                return;
            }
            filePickLauncher.launch("*/*");
        });

        lvFiles.setOnItemClickListener((parent, view, position, id) -> {
            if (position < 0 || position >= fileItems.size()) return;
            JSONObject item = fileItems.get(position);
            boolean isDir = item.optBoolean("is_dir", false);
            String path = item.optString("path", "");
            String name = item.optString("name", "file");
            if (isDir) {
                loadDirectory(path);
            } else {
                downloadRemoteFile(path, name);
            }
        });
    }

    private void loadDirectory(String path) {
        io.execute(() -> {
            try {
                String q = path.isEmpty() ? "" : "?path=" + Uri.encode(path);
                JSONObject res = client.getJson("/api/remote/browse" + q);
                currentFilesPath = res.optString("cwd", "");
                parentFilesPath = res.isNull("parent") ? null : res.optString("parent", null);
                JSONArray items = res.optJSONArray("items");
                List<String> labels = new ArrayList<>();
                List<JSONObject> objs = new ArrayList<>();
                if (items != null) {
                    for (int i = 0; i < items.length(); i++) {
                        JSONObject it = items.getJSONObject(i);
                        objs.add(it);
                        String prefix = it.optBoolean("is_dir") ? "[DIR]  " : "[FILE] ";
                        labels.add(prefix + it.optString("name"));
                    }
                }
                ui.post(() -> {
                    tvFilesCwd.setText(currentFilesPath);
                    fileItems.clear();
                    fileItems.addAll(objs);
                    lvFiles.setAdapter(new ArrayAdapter<>(this, android.R.layout.simple_list_item_1, labels));
                });
            } catch (Exception e) {
                toast("Browse failed: " + e.getMessage());
            }
        });
    }

    private void downloadRemoteFile(String remotePath, String fileName) {
        toast("Downloading " + fileName + "...");
        io.execute(() -> {
            try {
                String url = "/api/remote/download?path=" + Uri.encode(remotePath) + "&token=" + Uri.encode(client.getToken());
                byte[] bytes = client.downloadBytes(url);
                File dir = getExternalFilesDir(Environment.DIRECTORY_DOWNLOADS);
                if (dir == null) dir = getFilesDir();
                File out = new File(dir, fileName);
                try (FileOutputStream fos = new FileOutputStream(out)) {
                    fos.write(bytes);
                }
                toast("Saved to " + out.getAbsolutePath());
            } catch (Exception e) {
                toast("Download error: " + e.getMessage());
            }
        });
    }

    private void uploadSelectedUri(Uri uri) {
        toast("Sending file to laptop...");
        io.execute(() -> {
            try {
                String name = "shared_file";
                try (Cursor c = getContentResolver().query(uri, null, null, null, null)) {
                    if (c != null && c.moveToFirst()) {
                        int idx = c.getColumnIndex(OpenableColumns.DISPLAY_NAME);
                        if (idx >= 0) name = c.getString(idx);
                    }
                }
                ByteArrayOutputStream baos = new ByteArrayOutputStream();
                try (InputStream is = getContentResolver().openInputStream(uri)) {
                    byte[] buf = new byte[65536];
                    int n;
                    while (is != null && (n = is.read(buf)) != -1) {
                        baos.write(buf, 0, n);
                    }
                }
                JSONObject res = client.uploadFile(name, baos.toByteArray());
                toast("Sent " + res.optString("name", name) + " to laptop!");
            } catch (Exception e) {
                toast("Upload failed: " + e.getMessage());
            }
        });
    }

    private void connectSockets() {
        if (wsEvents != null) wsEvents.close(1000, "reconnect");
        if (wsControl != null) wsControl.close(1000, "reconnect");

        wsEvents = client.connectWs("/ws?token=" + Uri.encode(client.getToken()), new WebSocketListener() {
            @Override
            public void onOpen(@NonNull WebSocket webSocket, @NonNull Response response) {
                ui.post(() -> {
                    tvConnStatus.setText("ONLINE");
                    tvConnStatus.setTextColor(getColor(R.color.green_ok));
                    checkForAppUpdate(true);
                    refreshSecurityPosture();
                });
            }

            @Override
            public void onMessage(@NonNull WebSocket webSocket, @NonNull String text) {
                try {
                    JSONObject obj = new JSONObject(text);
                    String type = obj.optString("type", "");
                    String speaker = obj.optString("speaker", "");
                    String body = obj.optString("text", text);
                    String formatted = body;
                    if ("security_alert".equals(type)) {
                        JSONObject al = obj.optJSONObject("alert");
                        String rsn = al != null ? al.optString("reason", "Security Alert") : "Security Alert";
                        String plc = al != null ? al.optString("place", "") : "";
                        formatted = "🚨 SECURITY ALERT: " + rsn + (plc.isEmpty() ? "" : " (" + plc + ")");
                        toast("🚨 " + rsn);
                        refreshSecurityPosture();
                    } else if ("log".equals(type) && "user".equals(speaker)) {
                        formatted = "LAPTOP YOU: " + body;
                    } else if ("log".equals(type) && "jarvis".equals(speaker)) {
                        formatted = "JARVIS: " + body;
                    }
                    final String line = formatted;
                    ui.post(() -> appendLog(line));
                } catch (Exception e) {
                    ui.post(() -> appendLog(text));
                }
            }

            @Override
            public void onClosed(@NonNull WebSocket webSocket, int code, @NonNull String reason) {
                ui.post(() -> {
                    tvConnStatus.setText("OFFLINE");
                    tvConnStatus.setTextColor(getColor(R.color.amber_warn));
                });
            }

            @Override
            public void onFailure(@NonNull WebSocket webSocket, @NonNull Throwable t, Response response) {
                ui.post(() -> {
                    tvConnStatus.setText("OFFLINE");
                    tvConnStatus.setTextColor(getColor(R.color.red_danger));
                });
            }
        });

        wsControl = client.connectWs("/ws/control?token=" + Uri.encode(client.getToken()), new WebSocketListener() {});
    }

    private void startScreenStream() {
        if (!client.hasSession()) return;
        streaming = true;
        btnStreamToggle.setText("Stop Stream");
        wsScreen = client.connectWs("/ws/screen?token=" + Uri.encode(client.getToken()), new WebSocketListener() {
            @Override
            public void onMessage(@NonNull WebSocket webSocket, @NonNull ByteString bytes) {
                byte[] arr = bytes.toByteArray();
                Bitmap bmp = BitmapFactory.decodeByteArray(arr, 0, arr.length);
                if (bmp != null) {
                    ui.post(() -> ivScreen.setImageBitmap(bmp));
                }
            }

            @Override
            public void onFailure(@NonNull WebSocket webSocket, @NonNull Throwable t, Response response) {
                ui.post(() -> stopScreenStream());
            }
        });
    }

    private void stopScreenStream() {
        streaming = false;
        btnStreamToggle.setText("Start Stream");
        if (wsScreen != null) {
            wsScreen.close(1000, "stop");
            wsScreen = null;
        }
    }

    private void fetchTelemetry() {
        io.execute(() -> {
            try {
                JSONObject t = client.getJson("/api/remote/telemetry");
                String bat = t.isNull("battery_percent") ? "AC" : (t.optInt("battery_percent") + "%");
                String line = String.format("CPU: %.0f%%  |  RAM: %.0f%%  |  DISK: %.0f%%  |  BAT: %s",
                        t.optDouble("cpu_percent"), t.optDouble("ram_percent"),
                        t.optDouble("disk_percent"), bat);
                String win = "Active Window: " + t.optString("active_window", "--");
                ui.post(() -> {
                    tvTelemetry.setText(line);
                    tvActiveWin.setText(win);
                    tvConnStatus.setText("ONLINE");
                    tvConnStatus.setTextColor(getColor(R.color.green_ok));
                });
                long now = System.currentTimeMillis();
                if (now - lastUpdateCheckMs > 30000L) {
                    checkForAppUpdate(false);
                }
            } catch (Exception e) {
                String msg = e.getMessage() != null ? e.getMessage() : "";
                ui.post(() -> {
                    if (msg.contains("401")) {
                        tvConnStatus.setText(isTamil ? "மீண்டும் இணைகிறது..." : "RECONNECTING...");
                        tvConnStatus.setTextColor(getColor(R.color.amber_warn));
                    } else {
                        tvConnStatus.setText("OFFLINE");
                        tvConnStatus.setTextColor(getColor(R.color.red_danger));
                    }
                });
                if (client.hasDeviceToken()) {
                    tryAutoReconnect(false);
                }
            }
        });
    }

    private void setupUpdatesUi() {
        btnUpdatesTop.setOnClickListener(v -> openUpdatesScreen());
        findViewById(R.id.btnUpdatesBack).setOnClickListener(v -> updatesOverlay.setVisibility(View.GONE));
        findViewById(R.id.btnCheckUpdatesNow).setOnClickListener(v -> checkForAppUpdate(true));
        btnUpdateAction.setOnClickListener(v -> {
            if (downloadingUpdate) return;
            if (updateAvailable) downloadAndInstallUpdate();
            else checkForAppUpdate(true);
        });
    }

    private void openUpdatesScreen() {
        updatesOverlay.setVisibility(View.VISIBLE);
        if (client.hasSession() || client.hasRelay()) {
            checkForAppUpdate(true);
        } else {
            tvUpdateHeroTitle.setText("Pair or Setup Relay First");
            tvUpdateHeroSub.setText("Connect to your laptop or Render Cloud Relay to check for live updates.");
        }
    }

    private void computeInstalledApkInfoAsync() {
        io.execute(() -> {
            try {
                android.content.pm.PackageInfo pi = getPackageManager().getPackageInfo(getPackageName(), 0);
                installedLastUpdateMs = pi.lastUpdateTime;
                String src = pi.applicationInfo != null ? pi.applicationInfo.sourceDir : null;
                if (src != null) {
                    MessageDigest md = MessageDigest.getInstance("SHA-256");
                    try (java.io.FileInputStream fis = new java.io.FileInputStream(src)) {
                        byte[] buf = new byte[32768];
                        int n;
                        while ((n = fis.read(buf)) != -1) {
                            md.update(buf, 0, n);
                        }
                    }
                    byte[] dig = md.digest();
                    StringBuilder sb = new StringBuilder();
                    for (byte b : dig) sb.append(String.format(Locale.US, "%02x", b));
                    installedApkSha = sb.toString();
                }
            } catch (Exception ignored) {}
        });
    }

    private void checkForAppUpdate(boolean force) {
        if (!client.hasSession() && !client.hasRelay()) return;
        lastUpdateCheckMs = System.currentTimeMillis();
        if (force) {
            ui.post(() -> {
                tvUpdateBadgePill.setText("CHECKING...");
                tvUpdateHeroTitle.setText("Checking for updates...");
                tvUpdateHeroSub.setText("Checking Laptop & Render Cloud Relay...");
            });
        }
        io.execute(() -> {
            try {
                JSONObject info = null;
                JSONObject core = null;
                boolean viaRelay = false;
                if (client.hasSession()) {
                    try {
                        JSONObject status = client.getJson("/api/remote/updates/status");
                        info = status.optJSONObject("mobile_app");
                        core = status.optJSONObject("laptop_core");
                        if (info == null) info = client.getJson("/api/remote/app-version");
                    } catch (Exception ignored) {
                        info = null;
                    }
                }
                if ((info == null || !info.optBoolean("available", false)) && client.hasRelay()) {
                    info = client.relayGetJson("/api/relay/app-version" + (force ? "?force=1" : ""));
                    viaRelay = true;
                }
                if (info == null) {
                    throw new java.io.IOException("No update server reachable");
                }

                boolean avail = info.optBoolean("available", false);
                String sha = info.optString("sha256", "");
                int serverVerCode = info.optInt("version_code", 1);
                String serverVerName = info.optString("version_name", "1.0.0");
                long serverMtime = info.optLong("mtime_ms", 0L);
                long sizeBytes = info.optLong("size", 0L);
                double sizeMb = sizeBytes / (1024.0 * 1024.0);

                String installedShort = installedApkSha.isEmpty() ? "--" : installedApkSha.substring(0, Math.min(12, installedApkSha.length()));
                String serverShort = sha.isEmpty() ? "--" : sha.substring(0, Math.min(12, sha.length()));

                boolean shaDiffers = !sha.isEmpty() && (installedApkSha.isEmpty() || !sha.equalsIgnoreCase(installedApkSha));
                boolean isNewer = avail && (
                        serverVerCode > BuildConfig.VERSION_CODE
                                || (shaDiffers && (serverMtime > BuildConfig.BUILD_TIME_MS + 5000L
                                        || (installedLastUpdateMs > 0 && serverMtime > installedLastUpdateMs + 5000L)))
                );

                JSONArray notesArr = info.optJSONArray("release_notes");
                StringBuilder notesSb = new StringBuilder();
                if (notesArr != null && notesArr.length() > 0) {
                    for (int i = 0; i < notesArr.length(); i++) {
                        notesSb.append("• ").append(notesArr.optString(i)).append("\n");
                    }
                } else {
                    notesSb.append("• Latest stability & security improvements.\n");
                }
                String srcLabel = viaRelay ? "Render Cloud Relay" : "Local Laptop";
                String coreText = core != null
                        ? String.format(Locale.US, "Source: %s · Security PIN: %s",
                                srcLabel,
                                core.optBoolean("security_pin_enabled") ? "Active" : "Not Set")
                        : "Source: " + srcLabel;

                String installedStr = String.format(Locale.US, "Installed: v%s (%d) · SHA %s",
                        BuildConfig.VERSION_NAME, BuildConfig.VERSION_CODE, installedShort);
                String serverStr = avail
                        ? String.format(Locale.US, "%s Build: v%s (%d) · %.1f MB · SHA %s",
                                srcLabel, serverVerName, serverVerCode, sizeMb, serverShort)
                        : srcLabel + ": No APK built yet";

                pendingUpdateSha = sha;
                updateAvailable = isNewer;
                updateFromRelay = viaRelay;

                ui.post(() -> {
                    tvInstalledMeta.setText(installedStr);
                    tvServerMeta.setText(serverStr);
                    tvReleaseNotes.setText(notesSb.toString().trim());
                    tvLaptopCoreStatus.setText(coreText);

                    if (isNewer) {
                        btnUpdatesTop.setText("Update ●");
                        btnUpdatesTop.setTextColor(getColor(R.color.green_ok));
                        tvUpdateInfo.setText(String.format(Locale.US, "Update ready · v%s (%.1f MB)", serverVerName, sizeMb));
                        updateBanner.setVisibility(View.VISIBLE);
                        tvSystemUpdateSummary.setText(String.format(Locale.US, "Update available: v%s (%.1f MB)", serverVerName, sizeMb));
                        tvSystemUpdateSummary.setTextColor(getColor(R.color.green_ok));

                        tvUpdateBadgePill.setText("UPDATE READY");
                        tvUpdateBadgePill.setTextColor(getColor(R.color.green_ok));
                        tvUpdateHeroTitle.setText("Jarvis AI v" + serverVerName + " Ready");
                        tvUpdateHeroSub.setText(String.format(Locale.US, "%.1f MB · Verified SHA-256 package from your laptop.", sizeMb));
                        btnUpdateAction.setText("Download & Install");
                    } else {
                        btnUpdatesTop.setText("Updates");
                        btnUpdatesTop.setTextColor(getColor(R.color.text_muted));
                        updateBanner.setVisibility(View.GONE);
                        tvSystemUpdateSummary.setText("Up to date · v" + BuildConfig.VERSION_NAME);
                        tvSystemUpdateSummary.setTextColor(getColor(R.color.text_muted));

                        tvUpdateBadgePill.setText("UP TO DATE");
                        tvUpdateBadgePill.setTextColor(getColor(R.color.cyan_accent));
                        tvUpdateHeroTitle.setText("Your app is up to date");
                        tvUpdateHeroSub.setText("Running Jarvis AI v" + BuildConfig.VERSION_NAME + " (latest build on laptop).");
                        btnUpdateAction.setText("Check for Updates");
                    }
                });
            } catch (Exception e) {
                if (force) {
                    ui.post(() -> {
                        tvUpdateBadgePill.setText("ERROR");
                        tvUpdateBadgePill.setTextColor(getColor(R.color.amber_warn));
                        tvUpdateHeroTitle.setText("Could not check updates");
                        tvUpdateHeroSub.setText(e.getMessage() != null ? e.getMessage() : "Connection failed");
                    });
                }
            }
        });
    }

    private void downloadAndInstallUpdate() {
        if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.O
                && !getPackageManager().canRequestPackageInstalls()) {
            toast("Allow Jarvis AI to install updates, then tap Download & Install again.");
            Intent permIntent = new Intent(Settings.ACTION_MANAGE_UNKNOWN_APP_SOURCES,
                    Uri.parse("package:" + getPackageName()));
            startActivity(permIntent);
            return;
        }
        downloadingUpdate = true;
        ui.post(() -> {
            pbUpdateDownload.setVisibility(View.VISIBLE);
            pbUpdateDownload.setProgress(0);
            tvUpdateProgress.setVisibility(View.VISIBLE);
            tvUpdateProgress.setText("Starting download...");
            btnUpdateAction.setEnabled(false);
            btnUpdateAction.setText("Downloading...");
        });
        io.execute(() -> {
            try {
                JarvisClient.DownloadProgressListener prog = (read, total) -> {
                    int pct = total > 0 ? (int) Math.min(100, (read * 100L) / total) : 0;
                    double readMb = read / (1024.0 * 1024.0);
                    double totMb = total > 0 ? total / (1024.0 * 1024.0) : 0.0;
                    ui.post(() -> {
                        pbUpdateDownload.setProgress(pct);
                        tvUpdateProgress.setText(total > 0
                                ? String.format(Locale.US, "Downloading %.1f / %.1f MB (%d%%)", readMb, totMb, pct)
                                : String.format(Locale.US, "Downloading %.1f MB...", readMb));
                    });
                };
                byte[] apkBytes;
                if (updateFromRelay || !client.hasSession()) {
                    apkBytes = client.relayDownloadBytesWithProgress("/api/relay/app-apk", prog);
                } else {
                    try {
                        apkBytes = client.downloadBytesWithProgress("/api/remote/app-apk", prog);
                    } catch (Exception localErr) {
                        if (client.hasRelay()) {
                            apkBytes = client.relayDownloadBytesWithProgress("/api/relay/app-apk", prog);
                        } else {
                            throw localErr;
                        }
                    }
                }
                MessageDigest md = MessageDigest.getInstance("SHA-256");
                byte[] dig = md.digest(apkBytes);
                StringBuilder sb = new StringBuilder();
                for (byte b : dig) sb.append(String.format(Locale.US, "%02x", b));
                if (!pendingUpdateSha.isEmpty() && !pendingUpdateSha.equalsIgnoreCase(sb.toString())) {
                    throw new SecurityException("Update SHA-256 checksum mismatch — aborted.");
                }
                File dir = getExternalFilesDir(Environment.DIRECTORY_DOWNLOADS);
                if (dir == null) dir = getFilesDir();
                File apkFile = new File(dir, "jarvis-update.apk");
                try (FileOutputStream fos = new FileOutputStream(apkFile)) {
                    fos.write(apkBytes);
                }
                Uri uri = FileProvider.getUriForFile(this, getPackageName() + ".fileprovider", apkFile);
                Intent install = new Intent(Intent.ACTION_VIEW);
                install.setDataAndType(uri, "application/vnd.android.package-archive");
                install.addFlags(Intent.FLAG_GRANT_READ_URI_PERMISSION | Intent.FLAG_ACTIVITY_NEW_TASK);
                ui.post(() -> {
                    downloadingUpdate = false;
                    pbUpdateDownload.setVisibility(View.GONE);
                    tvUpdateProgress.setText("Verified! Launching installer...");
                    btnUpdateAction.setEnabled(true);
                    btnUpdateAction.setText("Install Now");
                    updateBanner.setVisibility(View.GONE);
                    startActivity(install);
                });
            } catch (Exception e) {
                ui.post(() -> {
                    downloadingUpdate = false;
                    pbUpdateDownload.setVisibility(View.GONE);
                    tvUpdateProgress.setText("Failed: " + e.getMessage());
                    btnUpdateAction.setEnabled(true);
                    btnUpdateAction.setText("Retry Download");
                });
                toast("Update failed: " + e.getMessage());
            }
        });
    }

    private void fetchLaptopLocation(boolean autoEnable) {
        if (!client.hasSession() && !client.hasRelay()) {
            toast("Connect to your laptop first.");
            return;
        }
        ui.post(() -> tvLocationStatus.setText("Location: Enabling & locating laptop..."));
        io.execute(() -> {
            try {
                JSONObject res = client.hasSession()
                        ? client.postJson("/api/remote/security/location", new JSONObject().put("auto_enable", autoEnable))
                        : executeRelayCommandAndWait("FIND_LOCATION", new JSONObject(), 15000);
                boolean ok = res.optBoolean("ok", false);
                if (!ok) {
                    ui.post(() -> tvLocationStatus.setText("Location: Unavailable (check laptop internet)"));
                    return;
                }
                double lat = res.optDouble("lat", 0.0);
                double lon = res.optDouble("lon", 0.0);
                double acc = res.optDouble("accuracy_m", 0.0);
                String src = res.optString("source", "unknown");
                String city = res.optString("city", "");
                String region = res.optString("region", "");
                String wifi = res.optString("wifi_ssid", "");
                String ts = res.optString("timestamp", "");
                String maps = res.optString("maps_url", "");
                lastMapsUrl = maps;

                String place = (!city.isEmpty() ? city : "") + (!region.isEmpty() ? ", " + region : "");
                String statusLine = String.format(Locale.US, "Location: %.5f, %.5f (%s)",
                        lat, lon, "windows_gps_wifi".equals(src) ? "Windows GPS/Wi-Fi" : "IP Geo");
                String detailLine = String.format(Locale.US, "%s · ±%.0fm · Wi-Fi: %s · %s",
                        place.isEmpty() ? "Active" : place,
                        acc,
                        wifi.isEmpty() ? "--" : wifi,
                        ts);
                ui.post(() -> {
                    tvLocationStatus.setText(statusLine);
                    tvLocationStatus.setTextColor(getColor(R.color.green_ok));
                    tvLocationDetail.setText(detailLine);
                });
            } catch (Exception e) {
                ui.post(() -> {
                    tvLocationStatus.setText("Location error: " + e.getMessage());
                    tvLocationStatus.setTextColor(getColor(R.color.red_danger));
                });
            }
        });
    }

    private void toggleLiveTrack() {
        liveTrackActive = !liveTrackActive;
        ui.removeCallbacks(liveTrackPoller);
        if (liveTrackActive) {
            btnLiveTrack.setText("Live Track: ON");
            btnLiveTrack.setTextColor(getColor(R.color.green_ok));
            ui.post(liveTrackPoller);
        } else {
            btnLiveTrack.setText("Live Track: OFF");
            btnLiveTrack.setTextColor(getColor(R.color.text_primary));
        }
    }

    private void runAlarmWithBiometric(boolean start) {
        runWithBiometric(
                isTamil ? "அவசர அலாரம்" : "Confirm Laptop Emergency Alarm",
                isTamil ? "லேப்டாப்பை unmute செய்து 60s அலாரம் ஒலிக்கும்" : "Unmutes laptop & rings loud siren for 60s",
                () -> triggerAlarm(start)
        );
    }

    private void triggerAlarm(boolean start) {
        if (!client.hasSession() && !client.hasRelay()) return;
        io.execute(() -> {
            try {
                if (client.hasSession()) {
                    JSONObject body = new JSONObject()
                            .put("action", start ? "start" : "stop")
                            .put("confirm", true)
                            .put("duration_sec", 60);
                    client.postJson("/api/remote/security/alarm", body);
                } else {
                    executeRelayCommandAndWait(
                            start ? "RING_ALARM" : "STOP_ALARM",
                            new JSONObject().put("duration_sec", 60),
                            10000
                    );
                }
                toast(start ? "Laptop emergency alarm ringing!" : "Laptop alarm stopped.");
                refreshSecurityPosture();
            } catch (Exception e) {
                toast("Alarm error: " + e.getMessage());
            }
        });
    }

    private void refreshSecurityPosture() {
        if (!client.hasSession()) return;
        io.execute(() -> {
            try {
                JSONObject s = client.getJson("/api/remote/security/status");
                boolean pin = s.optBoolean("pin_enabled", false);
                boolean loc = s.optBoolean("location_enabled", false);
                boolean alarm = s.optBoolean("alarm_active", false);
                boolean lost = s.optBoolean("lost_mode_active", false);
                int alertsCnt = s.optInt("alerts_count", 0);
                boolean def = s.optBoolean("defender_realtime", false);
                boolean fw = s.optBoolean("firewall_enabled", false);
                lastAuditEvents = s.optJSONArray("recent_audit");
                if (lastAuditEvents == null) lastAuditEvents = new JSONArray();
                lostModeActive = lost;
                String summary = String.format(Locale.US,
                        "Shield: PIN %s · Location %s · Defender %s · Firewall %s%s%s",
                        pin ? "ON" : "OFF",
                        loc ? "ON" : "OFF",
                        def ? "ON" : "OFF",
                        fw ? "ON" : "OFF",
                        alarm ? " · ALARM RINGING" : "",
                        lost ? " · LOST MODE" : "");
                ui.post(() -> {
                    tvSecurityPosture.setText(summary);
                    btnLostMode.setText(lost ? "Lost Mode: ON" : "Lost Mode: OFF");
                    btnLostMode.setTextColor(getColor(lost ? R.color.red_danger : R.color.amber_warn));
                    btnIntruderAlerts.setText("Intruder Alerts (" + alertsCnt + ")");
                });
            } catch (Exception ignored) {}
        });
    }

    private void showAuditDialog() {
        StringBuilder sb = new StringBuilder();
        for (int i = 0; i < lastAuditEvents.length(); i++) {
            sb.append(lastAuditEvents.optString(i)).append("\n\n");
        }
        new AlertDialog.Builder(this)
                .setTitle("Remote Security Audit Log")
                .setMessage(sb.length() > 0 ? sb.toString().trim() : "No audit events recorded yet.")
                .setPositiveButton("Close", null)
                .show();
    }

    private void toggleLostMode() {
        if (!client.hasSession() && !client.hasRelay()) {
            toast("Connect to your laptop first.");
            return;
        }
        boolean enable = !lostModeActive;
        io.execute(() -> {
            try {
                if (client.hasSession()) {
                    JSONObject body = new JSONObject()
                            .put("active", enable)
                            .put("lock_now", true)
                            .put("message", "This laptop is lost. Contact the owner.");
                    client.postJson("/api/remote/security/lost-mode", body);
                } else {
                    executeRelayCommandAndWait(
                            enable ? "LOST_MODE_ON" : "LOST_MODE_OFF",
                            new JSONObject().put("message", "This laptop is lost. Contact the owner."),
                            10000
                    );
                    lostModeActive = enable;
                }
                toast(enable ? "Lost Mode ON: Laptop locked & tracking." : "Lost Mode turned OFF.");
                refreshSecurityPosture();
            } catch (Exception e) {
                toast("Lost Mode error: " + e.getMessage());
            }
        });
    }

    private void showIntruderAlertsDialog() {
        if (!client.hasSession()) {
            toast("Connect to your laptop first.");
            return;
        }
        io.execute(() -> {
            try {
                JSONObject res = client.getJson("/api/remote/security/alerts?limit=15");
                JSONArray arr = res.optJSONArray("alerts");
                if (arr == null || arr.length() == 0) {
                    ui.post(() -> new AlertDialog.Builder(this)
                            .setTitle("Intruder & Security Alerts")
                            .setMessage("No intruder alerts recorded yet.")
                            .setPositiveButton("Close", null)
                            .show());
                    return;
                }
                JSONObject latest = arr.getJSONObject(0);
                String photoName = latest.optString("photo", "");
                Bitmap bmp = null;
                if (!photoName.isEmpty()) {
                    try {
                        byte[] imgBytes = client.downloadBytes("/api/remote/security/alerts/photo?name=" + Uri.encode(photoName));
                        bmp = BitmapFactory.decodeByteArray(imgBytes, 0, imgBytes.length);
                    } catch (Exception ignored) {}
                }

                StringBuilder sb = new StringBuilder();
                for (int i = 0; i < arr.length(); i++) {
                    JSONObject a = arr.getJSONObject(i);
                    JSONObject ch = a.optJSONObject("channels");
                    String chStr = ch != null
                            ? String.format(Locale.US, "Mobile:%s TG:%s WA:%s",
                                    ch.optBoolean("mobile") ? "✓" : "-",
                                    ch.optBoolean("telegram") ? "✓" : "-",
                                    ch.optBoolean("whatsapp") ? "✓" : "-")
                            : "";
                    sb.append("[").append(a.optString("timestamp")).append("]\n")
                            .append(a.optString("reason")).append(" · ").append(a.optString("who")).append("\n")
                            .append("Location: ").append(a.optString("place", "--"))
                            .append(" (").append(a.optString("lat", "--")).append(", ").append(a.optString("lon", "--")).append(")\n")
                            .append(chStr).append("\n\n");
                }

                final Bitmap finalBmp = bmp;
                final String mapsUrl = latest.optString("maps_url", "");
                ui.post(() -> {
                    LinearLayout box = new LinearLayout(this);
                    box.setOrientation(LinearLayout.VERTICAL);
                    box.setPadding(32, 16, 32, 8);
                    if (finalBmp != null) {
                        ImageView iv = new ImageView(this);
                        iv.setImageBitmap(finalBmp);
                        iv.setAdjustViewBounds(true);
                        iv.setMaxHeight(460);
                        box.addView(iv);
                    }
                    ScrollView sv = new ScrollView(this);
                    TextView tv = new TextView(this);
                    tv.setText(sb.toString().trim());
                    tv.setTextSize(12f);
                    tv.setPadding(0, 14, 0, 0);
                    sv.addView(tv);
                    box.addView(sv);

                    AlertDialog.Builder b = new AlertDialog.Builder(this)
                            .setTitle("Intruder & Security Alerts")
                            .setView(box)
                            .setPositiveButton("Close", null);
                    if (!mapsUrl.isEmpty()) {
                        b.setNeutralButton("Open Latest in Maps", (d, w) ->
                                startActivity(new Intent(Intent.ACTION_VIEW, Uri.parse(mapsUrl))));
                    }
                    b.show();
                });
            } catch (Exception e) {
                toast("Failed to load alerts: " + e.getMessage());
            }
        });
    }

    private void showAlertChannelsDialog() {
        if (!client.hasSession()) {
            toast("Connect to your laptop first.");
            return;
        }
        io.execute(() -> {
            JSONObject cfg = new JSONObject();
            try {
                cfg = client.getJson("/api/remote/security/alert-channels").optJSONObject("config");
                if (cfg == null) cfg = new JSONObject();
            } catch (Exception ignored) {}
            final JSONObject cur = cfg;
            ui.post(() -> {
                LinearLayout box = new LinearLayout(this);
                box.setOrientation(LinearLayout.VERTICAL);
                box.setPadding(36, 16, 36, 8);

                TextView info = new TextView(this);
                info.setText(String.format(Locale.US,
                        "Mobile App alerts are always ON.\nTelegram: %s | WhatsApp (CallMeBot): %s\n(Leave token/key blank to keep existing)",
                        cur.optBoolean("telegram_configured") ? "Configured" : "Not set",
                        cur.optBoolean("whatsapp_configured") ? "Configured" : "Not set"));
                info.setTextSize(12f);
                box.addView(info);

                EditText etTgTok = new EditText(this);
                etTgTok.setHint("Telegram Bot Token (" + cur.optString("telegram_bot_token_masked", "optional") + ")");
                EditText etTgChat = new EditText(this);
                etTgChat.setHint("Telegram Chat ID");
                etTgChat.setText(cur.optString("telegram_chat_id", ""));

                EditText etWaPhone = new EditText(this);
                etWaPhone.setHint("WhatsApp Phone (+91...)");
                etWaPhone.setText(cur.optString("whatsapp_phone", ""));
                EditText etWaKey = new EditText(this);
                etWaKey.setHint("CallMeBot WhatsApp API Key (" + cur.optString("whatsapp_apikey_masked", "optional") + ")");

                box.addView(etTgTok);
                box.addView(etTgChat);
                box.addView(etWaPhone);
                box.addView(etWaKey);

                new AlertDialog.Builder(this)
                        .setTitle("WhatsApp & Telegram Alerts")
                        .setView(box)
                        .setPositiveButton("Save", (d, w) -> io.execute(() -> {
                            try {
                                JSONObject payload = new JSONObject()
                                        .put("telegram_bot_token", etTgTok.getText().toString().trim())
                                        .put("telegram_chat_id", etTgChat.getText().toString().trim())
                                        .put("whatsapp_phone", etWaPhone.getText().toString().trim())
                                        .put("whatsapp_callmebot_apikey", etWaKey.getText().toString().trim());
                                client.postJson("/api/remote/security/alert-channels", payload);
                                toast("Alert channels saved!");
                            } catch (Exception e) {
                                toast("Save failed: " + e.getMessage());
                            }
                        }))
                        .setNegativeButton("Cancel", null)
                        .show();
            });
        });
    }

    private void triggerIntruderTest() {
        if (!client.hasSession()) {
            toast("Connect to your laptop first.");
            return;
        }
        toast("Capturing selfie + location & sending alert...");
        io.execute(() -> {
            try {
                JSONObject res = client.postJson("/api/remote/security/intruder-test", new JSONObject());
                JSONObject al = res.optJSONObject("alert");
                JSONObject ch = al != null ? al.optJSONObject("channels") : null;
                String msg = ch != null
                        ? String.format(Locale.US, "Alert sent! Mobile:%s TG:%s WA:%s",
                                ch.optBoolean("mobile") ? "OK" : "-",
                                ch.optBoolean("telegram") ? "OK" : "Not configured",
                                ch.optBoolean("whatsapp") ? "OK" : "Not configured")
                        : "Alert recorded!";
                toast(msg);
                refreshSecurityPosture();
            } catch (Exception e) {
                toast("Test alert failed: " + e.getMessage());
            }
        });
    }

    private void showWifiGuardDialog() {
        if (!client.hasSession()) {
            toast(isTamil ? "முதலில் லேப்டாப்புடன் இணையுங்கள்." : "Connect to your laptop first.");
            return;
        }
        io.execute(() -> {
            try {
                JSONObject cfg = client.getJson("/api/remote/security/wifi-guard");
                boolean wifiOn = cfg.optBoolean("wifi_guard_enabled", false);
                boolean batOn = cfg.optBoolean("battery_guard_enabled", true);
                String curSsid = cfg.optString("current_ssid", "--");
                JSONArray trusted = cfg.optJSONArray("trusted_ssids");
                StringBuilder sb = new StringBuilder();
                if (trusted != null) {
                    for (int i = 0; i < trusted.length(); i++) {
                        if (i > 0) sb.append(", ");
                        sb.append(trusted.optString(i));
                    }
                }
                ui.post(() -> {
                    LinearLayout box = new LinearLayout(this);
                    box.setOrientation(LinearLayout.VERTICAL);
                    box.setPadding(36, 16, 36, 8);
                    TextView tv = new TextView(this);
                    tv.setText("Current Wi-Fi: " + curSsid + "\nTrusted Wi-Fi: " + (sb.length() > 0 ? sb.toString() : "None"));
                    tv.setTextSize(12f);
                    CheckBox cbWifi = new CheckBox(this);
                    cbWifi.setText("Lock & Alert on Unknown Wi-Fi");
                    cbWifi.setChecked(wifiOn);
                    CheckBox cbBat = new CheckBox(this);
                    cbBat.setText("Battery Full (>=98%) & Critical (<=15%) Alerts");
                    cbBat.setChecked(batOn);
                    CheckBox cbTrustCur = new CheckBox(this);
                    cbTrustCur.setText("Add '" + curSsid + "' to Trusted Wi-Fi");
                    cbTrustCur.setChecked(false);
                    box.addView(tv);
                    box.addView(cbWifi);
                    box.addView(cbBat);
                    if (!curSsid.isEmpty() && !"--".equals(curSsid)) box.addView(cbTrustCur);

                    new AlertDialog.Builder(this)
                            .setTitle("Wi-Fi & Battery Guard")
                            .setView(box)
                            .setPositiveButton("Save", (d, w) -> io.execute(() -> {
                                try {
                                    client.postJson("/api/remote/security/wifi-guard", new JSONObject()
                                            .put("wifi_guard_enabled", cbWifi.isChecked())
                                            .put("battery_guard_enabled", cbBat.isChecked())
                                            .put("trust_current_wifi", cbTrustCur.isChecked()));
                                    toast("Guard settings saved!");
                                } catch (Exception e) {
                                    toast("Save failed: " + e.getMessage());
                                }
                            }))
                            .setNegativeButton("Cancel", null)
                            .show();
                });
            } catch (Exception e) {
                toast("Failed to load Guard config: " + e.getMessage());
            }
        });
    }

    private void captureWebcamSnap() {
        if (!client.hasSession() && !client.hasRelay()) {
            toast("Connect to laptop or Render Relay first.");
            return;
        }
        toast(isTamil ? "கேமரா படம் எடுக்கப்படுகிறது..." : "Capturing laptop webcam...");
        io.execute(() -> {
            try {
                byte[] jpg = null;
                if (client.hasSession()) {
                    try {
                        jpg = client.downloadBytes("/api/remote/security/webcam");
                    } catch (Exception ignored) {}
                }
                if (jpg == null && client.hasRelay()) {
                    JSONObject enq = client.relayPostJson("/api/relay/commands",
                            new JSONObject().put("kind", "WEBCAM_SNAP").put("payload", new JSONObject()));
                    String cmdId = enq.optString("id", "");
                    for (int i = 0; i < 10 && jpg == null && !cmdId.isEmpty(); i++) {
                        Thread.sleep(600);
                        JSONObject st = client.relayGetJson("/api/relay/status");
                        JSONArray arr = st.optJSONArray("commands");
                        if (arr != null) {
                            for (int j = 0; j < arr.length(); j++) {
                                JSONObject c = arr.getJSONObject(j);
                                if (cmdId.equals(c.optString("id")) && "completed".equals(c.optString("status"))) {
                                    JSONObject r = c.optJSONObject("result");
                                    String b64 = r != null ? r.optString("image_b64", "") : "";
                                    if (!b64.isEmpty()) {
                                        jpg = android.util.Base64.decode(b64, android.util.Base64.DEFAULT);
                                    }
                                    break;
                                }
                            }
                        }
                    }
                }
                if (jpg == null) {
                    toast("Webcam unavailable.");
                    return;
                }
                Bitmap bmp = BitmapFactory.decodeByteArray(jpg, 0, jpg.length);
                ui.post(() -> {
                    ImageView iv = new ImageView(this);
                    iv.setImageBitmap(bmp);
                    iv.setAdjustViewBounds(true);
                    iv.setMaxHeight(720);
                    new AlertDialog.Builder(this)
                            .setTitle(isTamil ? "லேப்டாப் கேமரா" : "Laptop Webcam Snap")
                            .setView(iv)
                            .setPositiveButton("Close", null)
                            .show();
                });
            } catch (Exception e) {
                toast("Webcam error: " + e.getMessage());
            }
        });
    }

    private void toggleSmartDevice(String alias) {
        if (!client.hasSession() && !client.hasRelay()) {
            toast("Connect to laptop or Render Relay first.");
            return;
        }
        io.execute(() -> {
            try {
                if (client.hasSession()) {
                    JSONObject res = client.postJson("/api/remote/smart-home",
                            new JSONObject().put("action", "toggle").put("device", alias));
                    toast(res.optString("message", alias + " toggled"));
                } else {
                    client.relayPostJson("/api/relay/commands", new JSONObject()
                            .put("kind", "SMART_HOME")
                            .put("payload", new JSONObject().put("action", "toggle").put("device", alias)));
                    toast("Sent Smart Room command: " + alias);
                }
            } catch (Exception e) {
                toast("Smart Room: " + e.getMessage());
            }
        });
    }

    private void scanSmartDevices() {
        if (!client.hasSession()) {
            toast("Connect on Wi-Fi to scan local smart devices.");
            return;
        }
        toast("Scanning Wi-Fi for smart plugs & bulbs...");
        io.execute(() -> {
            try {
                JSONObject res = client.postJson("/api/remote/smart-home",
                        new JSONObject().put("action", "scan"));
                JSONArray arr = res.optJSONArray("scanned");
                StringBuilder sb = new StringBuilder();
                if (arr != null) {
                    for (int i = 0; i < arr.length(); i++) {
                        JSONObject d = arr.getJSONObject(i);
                        sb.append("• IP: ").append(d.optString("ip"))
                                .append(" | ID: ").append(d.optString("gwId"))
                                .append(" (v").append(d.optString("version")).append(")\n");
                    }
                }
                ui.post(() -> new AlertDialog.Builder(this)
                        .setTitle("Discovered Wi-Fi Devices")
                        .setMessage(sb.length() > 0 ? sb.toString().trim() : "No Tuya/SmartLife devices found on local Wi-Fi.")
                        .setPositiveButton("Close", null)
                        .show());
            } catch (Exception e) {
                toast("Scan error: " + e.getMessage());
            }
        });
    }

    private void showAddSmartDeviceDialog() {
        if (!client.hasSession()) {
            toast("Connect on Wi-Fi to add smart devices.");
            return;
        }
        LinearLayout box = new LinearLayout(this);
        box.setOrientation(LinearLayout.VERTICAL);
        box.setPadding(36, 16, 36, 8);
        EditText etName = new EditText(this);
        etName.setHint("Name (e.g. Room Lights, AC, Geyser)");
        EditText etDriver = new EditText(this);
        etDriver.setHint("Driver: tuya | home_assistant | broadlink");
        EditText etIp = new EditText(this);
        etIp.setHint("Device IP (e.g. 192.168.1.50)");
        EditText etId = new EditText(this);
        etId.setHint("Tuya Device ID OR HA entity_id (switch.geyser)");
        EditText etKey = new EditText(this);
        etKey.setHint("Tuya Local Key (if tuya)");
        box.addView(etName);
        box.addView(etDriver);
        box.addView(etIp);
        box.addView(etId);
        box.addView(etKey);

        new AlertDialog.Builder(this)
                .setTitle("Add Smart Room Device")
                .setView(box)
                .setPositiveButton("Save", (d, w) -> io.execute(() -> {
                    try {
                        String idOrEntity = etId.getText().toString().trim();
                        String drv = etDriver.getText().toString().trim().toLowerCase();
                        if (drv.isEmpty()) drv = idOrEntity.contains(".") ? "home_assistant" : "tuya";
                        JSONObject body = new JSONObject()
                                .put("action", "add_device")
                                .put("name", etName.getText().toString().trim())
                                .put("driver", drv)
                                .put("ip", etIp.getText().toString().trim())
                                .put("device_id", idOrEntity.contains(".") ? "" : idOrEntity)
                                .put("entity_id", idOrEntity.contains(".") ? idOrEntity : "")
                                .put("local_key", etKey.getText().toString().trim());
                        client.postJson("/api/remote/smart-home", body);
                        toast("Smart device saved!");
                    } catch (Exception e) {
                        toast("Save failed: " + e.getMessage());
                    }
                }))
                .setNegativeButton("Cancel", null)
                .show();
    }

    private void connectRelaySocket() {
        if (!client.hasRelay()) return;
        if (wsRelay != null) wsRelay.close(1000, "reconnect");
        wsRelay = client.connectRelayWs("/ws/mobile", new WebSocketListener() {
            @Override
            public void onMessage(@NonNull WebSocket webSocket, @NonNull String text) {
                try {
                    JSONObject obj = new JSONObject(text);
                    String type = obj.optString("type", "");
                    if ("laptop_online".equals(type)) {
                        toast("🟢 Laptop just connected to the internet!");
                        ui.post(() -> appendLog("CLOUD RELAY: 🟢 Laptop is back ONLINE!"));
                        refreshRelayStatus();
                        if (client.hasDeviceToken()) tryAutoReconnect(true);
                    } else if ("laptop_offline".equals(type)) {
                        ui.post(() -> appendLog("CLOUD RELAY: Laptop went offline."));
                        refreshRelayStatus();
                    } else if ("command_result".equals(type)) {
                        boolean ok = obj.optBoolean("ok", false);
                        toast("Cloud Command " + (ok ? "executed!" : "failed."));
                        ui.post(() -> appendLog("CLOUD RESULT: " + obj.optString("result", "")));
                        refreshRelayStatus();
                        if (ok && client.hasDeviceToken()) {
                            ui.postDelayed(() -> tryAutoReconnect(true), 2500);
                        }
                    } else if ("snapshot".equals(type)) {
                        refreshRelayStatus();
                    }
                } catch (Exception ignored) {}
            }
        });
    }

    private void tryAutoReconnect(boolean force) {
        if ((!client.hasDeviceToken() && !client.hasRelay()) || autoReconnecting) return;
        long now = System.currentTimeMillis();
        if (!force && (now - lastAutoReconnectMs) < 12000L) return;
        lastAutoReconnectMs = now;
        autoReconnecting = true;
        io.execute(() -> {
            try {
                boolean ok = client.hasDeviceToken() && client.autoReconnectWithDeviceToken(client.getBaseUrl());
                String discoveredLanUrl = "";
                boolean cloudOnline = false;
                JSONObject cloudTelemetry = null;
                if (!ok && client.hasRelay()) {
                    try {
                        JSONObject res = client.relayGetJson("/api/relay/status");
                        JSONObject lap = res.optJSONObject("laptop");
                        cloudOnline = lap != null && lap.optBoolean("online", false);
                        cloudTelemetry = lap != null ? lap.optJSONObject("telemetry") : null;
                        discoveredLanUrl = lap != null ? lap.optString("lan_url", "") : "";
                        if (client.hasDeviceToken() && !discoveredLanUrl.isEmpty() && !discoveredLanUrl.equals(client.getBaseUrl())) {
                            ok = client.autoReconnectWithDeviceToken(discoveredLanUrl);
                        }
                        // Zero-QR auto-pair via Render if device_token missing or rejected
                        if (!ok && cloudOnline) {
                            JSONObject enq = client.relayPostJson("/api/relay/commands",
                                    new JSONObject().put("kind", "PAIR_DEVICE").put("payload", new JSONObject()));
                            String cmdId = enq.optString("id", "");
                            for (int attempt = 0; attempt < 8 && !ok && !cmdId.isEmpty(); attempt++) {
                                Thread.sleep(500);
                                JSONObject st = client.relayGetJson("/api/relay/status");
                                JSONArray arr = st.optJSONArray("commands");
                                if (arr != null) {
                                    for (int i = 0; i < arr.length(); i++) {
                                        JSONObject c = arr.getJSONObject(i);
                                        if (cmdId.equals(c.optString("id")) && "completed".equals(c.optString("status"))) {
                                            JSONObject rObj = c.optJSONObject("result");
                                            if (rObj != null) {
                                                String newDevTok = rObj.optString("device_token", "");
                                                String newLan = rObj.optString("lan_url", discoveredLanUrl);
                                                if (!newDevTok.isEmpty()) {
                                                    client.saveDeviceToken(newDevTok);
                                                }
                                                if (!newLan.isEmpty()) {
                                                    ok = client.autoReconnectWithDeviceToken(newLan);
                                                }
                                            }
                                            break;
                                        }
                                    }
                                }
                            }
                        }
                    } catch (Exception ignored) {}
                }
                if (ok) {
                    ui.post(() -> {
                        pairOverlay.setVisibility(View.GONE);
                        tvConnStatus.setText("ONLINE");
                        tvConnStatus.setTextColor(getColor(R.color.green_ok));
                        if (!client.getBaseUrl().isEmpty()) etServerUrl.setText(client.getBaseUrl());
                        connectSockets();
                    });
                    toast(isTamil ? "லேப்டாப்புடன் தானாக இணைக்கப்பட்டது!" : "Auto-paired with laptop!");
                } else if (cloudOnline) {
                    final JSONObject telFinal = cloudTelemetry;
                    ui.post(() -> {
                        pairOverlay.setVisibility(View.GONE);
                        tvConnStatus.setText("CLOUD ONLINE");
                        tvConnStatus.setTextColor(getColor(R.color.green_ok));
                        if (telFinal != null) {
                            double cpu = telFinal.optDouble("cpu", 0);
                            double ram = telFinal.optDouble("ram", 0);
                            double disk = telFinal.optDouble("disk", 0);
                            int bat = telFinal.optInt("battery", -1);
                            String batStr = bat >= 0 ? (bat + "%") : "--";
                            tvTelemetry.setText(String.format(Locale.US, "CPU: %.0f%%  |  RAM: %.0f%%  |  DISK: %.0f%%  |  BAT: %s", cpu, ram, disk, batStr));
                        }
                    });
                    toast(isTamil ? "Render Cloud மூலம் இணைக்கப்பட்டது (QR தேவையில்லை)!" : "Connected via Render Cloud (No QR needed)!");
                } else {
                    ui.post(() -> {
                        tvConnStatus.setText(isTamil ? "மீண்டும் இணை" : "RE-PAIR");
                        tvConnStatus.setTextColor(getColor(R.color.amber_warn));
                    });
                }
            } finally {
                autoReconnecting = false;
            }
        });
    }

    private void manualRefreshRelayStatus() {
        if (!client.hasRelay()) {
            toast("Tap Setup in Render Cloud Relay card first.");
            showRelayConfigDialog();
            return;
        }
        ui.post(() -> {
            tvRelayStatus.setText(isTamil ? "லேப்டாப் நிலை சரிபார்க்கப்படுகிறது..." : "Checking laptop live status...");
            tvRelayStatus.setTextColor(getColor(R.color.cyan_accent));
        });
        io.execute(() -> {
            try {
                // Live PING confirms laptop is genuinely awake & responding right now
                boolean pingOk = false;
                boolean jarvisFromPing = false;
                try {
                    JSONObject pingRes = executeRelayCommandAndWait("PING", new JSONObject(), 5000);
                    pingOk = pingRes.optBoolean("pong", false);
                    jarvisFromPing = pingRes.optBoolean("jarvis_running", false);
                } catch (Exception ignored) {}

                JSONObject res = client.relayGetJson("/api/relay/status");
                JSONObject lap = res.optJSONObject("laptop");
                JSONArray cmds = res.optJSONArray("commands");
                boolean online = pingOk || (lap != null && lap.optBoolean("online", false));
                boolean jarvisUp = pingOk ? jarvisFromPing : (lap != null && lap.optBoolean("jarvis_running", false));
                String wifi = lap != null ? lap.optString("wifi_ssid", "") : "";
                int queued = 0;
                if (cmds != null) {
                    for (int i = 0; i < cmds.length(); i++) {
                        if ("queued".equals(cmds.getJSONObject(i).optString("status"))) queued++;
                    }
                }
                String txt = String.format(Locale.US,
                        "Relay: Laptop %s · JARVIS %s · Queued: %d%s",
                        online ? "ONLINE" : "OFFLINE",
                        jarvisUp ? "RUNNING" : "STOPPED",
                        queued,
                        wifi.isEmpty() ? "" : " · Wi-Fi: " + wifi);
                JSONObject tel = lap != null ? lap.optJSONObject("telemetry") : null;
                ui.post(() -> {
                    tvRelayStatus.setText(txt);
                    tvRelayStatus.setTextColor(getColor(online ? R.color.green_ok : R.color.amber_warn));
                    if (!client.hasSession()) {
                        tvConnStatus.setText(online ? "CLOUD ONLINE" : "OFFLINE");
                        tvConnStatus.setTextColor(getColor(online ? R.color.green_ok : R.color.red_danger));
                        if (online) pairOverlay.setVisibility(View.GONE);
                    }
                    if (online && tel != null && tel.has("cpu_percent") && !client.hasSession()) {
                        String bat = tel.isNull("battery_percent") ? "AC" : (tel.optInt("battery_percent") + "%");
                        tvTelemetry.setText(String.format(Locale.US, "CPU: %.0f%%  |  RAM: %.0f%%  |  DISK: %.0f%%  |  BAT: %s",
                                tel.optDouble("cpu_percent"), tel.optDouble("ram_percent"),
                                tel.optDouble("disk_percent"), bat));
                        tvActiveWin.setText("Active Window: " + tel.optString("active_window", "--"));
                    }
                });
                toast(online ? "Laptop is ONLINE" : "Laptop is OFFLINE");
                if (online && !client.hasSession()) {
                    tryAutoReconnect(true);
                }
            } catch (Exception e) {
                ui.post(() -> {
                    tvRelayStatus.setText("Relay error: " + e.getMessage());
                    tvRelayStatus.setTextColor(getColor(R.color.red_danger));
                    if (!client.hasSession()) {
                        tvConnStatus.setText("OFFLINE");
                        tvConnStatus.setTextColor(getColor(R.color.red_danger));
                    }
                });
                toast("Relay check failed: " + e.getMessage());
            }
        });
    }

    private void refreshRelayStatus() {
        if (!client.hasRelay()) return;
        io.execute(() -> {
            try {
                JSONObject res = client.relayGetJson("/api/relay/status");
                JSONObject lap = res.optJSONObject("laptop");
                JSONArray cmds = res.optJSONArray("commands");
                boolean online = lap != null && lap.optBoolean("online", false);
                boolean jarvisUp = lap != null && lap.optBoolean("jarvis_running", false);
                String wifi = lap != null ? lap.optString("wifi_ssid", "") : "";
                int queued = 0;
                if (cmds != null) {
                    for (int i = 0; i < cmds.length(); i++) {
                        if ("queued".equals(cmds.getJSONObject(i).optString("status"))) queued++;
                    }
                }
                String txt = String.format(Locale.US,
                        "Relay: Laptop %s · JARVIS %s · Queued: %d%s",
                        online ? "ONLINE" : "OFFLINE",
                        jarvisUp ? "RUNNING" : "STOPPED",
                        queued,
                        wifi.isEmpty() ? "" : " · Wi-Fi: " + wifi);
                JSONObject tel = lap != null ? lap.optJSONObject("telemetry") : null;
                ui.post(() -> {
                    tvRelayStatus.setText(txt);
                    tvRelayStatus.setTextColor(getColor(online ? R.color.green_ok : R.color.amber_warn));
                    if (!client.hasSession()) {
                        tvConnStatus.setText(online ? "CLOUD ONLINE" : "OFFLINE");
                        tvConnStatus.setTextColor(getColor(online ? R.color.green_ok : R.color.red_danger));
                    }
                    if (online && tel != null && tel.has("cpu_percent") && !client.hasSession()) {
                        String bat = tel.isNull("battery_percent") ? "AC" : (tel.optInt("battery_percent") + "%");
                        tvTelemetry.setText(String.format(Locale.US, "CPU: %.0f%%  |  RAM: %.0f%%  |  DISK: %.0f%%  |  BAT: %s",
                                tel.optDouble("cpu_percent"), tel.optDouble("ram_percent"),
                                tel.optDouble("disk_percent"), bat));
                        tvActiveWin.setText("Active Window: " + tel.optString("active_window", "--"));
                    }
                });
            } catch (Exception e) {
                ui.post(() -> {
                    tvRelayStatus.setText("Relay error: " + e.getMessage());
                    tvRelayStatus.setTextColor(getColor(R.color.red_danger));
                });
            }
        });
    }

    private void showRelayConfigDialog() {
        LinearLayout box = new LinearLayout(this);
        box.setOrientation(LinearLayout.VERTICAL);
        box.setPadding(36, 16, 36, 8);
        EditText etUrl = new EditText(this);
        etUrl.setHint("https://jarvis-cloud-relay.onrender.com");
        etUrl.setText(client.getRelayUrl());
        EditText etSec = new EditText(this);
        etSec.setHint("Render RELAY_SECRET");
        etSec.setText(client.getRelaySecret());
        box.addView(etUrl);
        box.addView(etSec);

        new AlertDialog.Builder(this)
                .setTitle("Render Cloud Relay Setup")
                .setView(box)
                .setPositiveButton("Save", (d, w) -> {
                    String u = etUrl.getText().toString().trim();
                    String s = etSec.getText().toString().trim();
                    client.saveRelay(u, s);
                    if (client.hasSession()) {
                        io.execute(() -> {
                            try {
                                client.postJson("/api/remote/cloud-relay",
                                        new JSONObject().put("relay_url", u).put("relay_secret", s));
                            } catch (Exception ignored) {}
                        });
                    }
                    connectRelaySocket();
                    refreshRelayStatus();
                    toast("Render Cloud Relay saved!");
                })
                .setNegativeButton("Cancel", null)
                .show();
    }

    private JSONObject executeRelayCommandAndWait(String kind, JSONObject payload, int timeoutMs) throws Exception {
        JSONObject enq = client.relayPostJson("/api/relay/commands",
                new JSONObject().put("kind", kind).put("payload", payload != null ? payload : new JSONObject()));
        String cmdId = enq.optString("id", "");
        if (cmdId.isEmpty()) {
            throw new java.io.IOException("Failed to queue cloud command");
        }
        long deadline = System.currentTimeMillis() + Math.max(3000, timeoutMs);
        while (System.currentTimeMillis() < deadline) {
            Thread.sleep(450);
            JSONObject st = client.relayGetJson("/api/relay/status");
            JSONArray arr = st.optJSONArray("commands");
            if (arr != null) {
                for (int i = 0; i < arr.length(); i++) {
                    JSONObject c = arr.optJSONObject(i);
                    if (c != null && cmdId.equals(c.optString("id"))) {
                        String status = c.optString("status", "");
                        if ("completed".equals(status)) {
                            JSONObject rObj = c.optJSONObject("result");
                            return rObj != null ? rObj : new JSONObject().put("ok", true);
                        } else if ("failed".equals(status)) {
                            JSONObject rObj = c.optJSONObject("result");
                            String err = rObj != null ? rObj.optString("error", "Cloud command failed") : "Cloud command failed";
                            throw new java.io.IOException(err);
                        }
                        break;
                    }
                }
            }
        }
        throw new java.io.IOException("Laptop did not respond via Render Cloud in time");
    }

    private void sendRelayCommand(String kind, JSONObject payload) {
        if (!client.hasRelay()) {
            toast("Tap Setup in Render Cloud Relay card first.");
            showRelayConfigDialog();
            return;
        }
        io.execute(() -> {
            try {
                if ("START_JARVIS".equals(kind)) {
                    ui.post(() -> tvRelayStatus.setText(isTamil ? "ஜார்விஸ் தொடங்கப்படுகிறது..." : "Relay: Starting JARVIS..."));
                }
                JSONObject res = client.relayPostJson("/api/relay/commands",
                        new JSONObject().put("kind", kind).put("payload", payload));
                String st = res.optString("status", "queued");
                toast("dispatched".equals(st)
                        ? "Sent live to laptop: " + kind
                        : "Laptop offline — queued (" + kind + ") for reconnect!");
                refreshRelayStatus();
                ui.postDelayed(this::refreshRelayStatus, 2500);
            } catch (Exception e) {
                toast("Relay command failed: " + e.getMessage());
            }
        });
    }

    private void showStartJarvisModeDialog() {
        if (!client.hasRelay()) {
            toast("Tap Setup in Render Cloud Relay card first.");
            showRelayConfigDialog();
            return;
        }
        String[] items = isTamil
                ? new String[]{"சைலன்ட் ஸ்டார்ட் (மறைமுகமாக பின்னணியில்)", "திரையில் காட்டு (HUD Screen Visible)"}
                : new String[]{"Silent / Stealth Start (Hidden background)", "Show Screen (Visible HUD Window)"};
        new AlertDialog.Builder(this)
                .setTitle(isTamil ? "ஜார்விஸ் தொடங்கும் முறை" : "Start JARVIS Mode")
                .setItems(items, (d, which) -> {
                    try {
                        String mode = (which == 0) ? "stealth" : "visible";
                        sendRelayCommand("START_JARVIS", new JSONObject().put("mode", mode));
                    } catch (Exception ignored) {}
                })
                .setNegativeButton(isTamil ? "ரத்து" : "Cancel", null)
                .show();
    }

    private void showQueueCloudCommandDialog() {
        final String[] labels = {
                "Find Live Location",
                "Lock Laptop",
                "Ring Alarm (60s)",
                "Stop Alarm",
                "Lost Mode ON",
                "Lost Mode OFF",
                "Ping Watchdog"
        };
        final String[] kinds = {
                "FIND_LOCATION",
                "LOCK_LAPTOP",
                "RING_ALARM",
                "STOP_ALARM",
                "LOST_MODE_ON",
                "LOST_MODE_OFF",
                "PING"
        };
        new AlertDialog.Builder(this)
                .setTitle(isTamil ? "மேகக் கட்டளை வரிசை" : "Queue Cloud Command")
                .setItems(labels, (d, which) -> sendRelayCommand(kinds[which], new JSONObject()))
                .show();
    }

    private void applyLanguage() {
        btnLangToggle.setText(isTamil ? "EN" : "தமிழ்");
        BottomNavigationView nav = findViewById(R.id.bottomNav);
        if (nav != null) {
            nav.getMenu().findItem(R.id.nav_hud).setTitle(isTamil ? "முகப்பு" : "HUD");
            nav.getMenu().findItem(R.id.nav_screen).setTitle(isTamil ? "திரை" : "Screen");
            nav.getMenu().findItem(R.id.nav_pad).setTitle(isTamil ? "கட்டுப்பாடு" : "Control");
            nav.getMenu().findItem(R.id.nav_system).setTitle(isTamil ? "கணினி" : "System");
            nav.getMenu().findItem(R.id.nav_files).setTitle(isTamil ? "கோப்புகள்" : "Files");
        }
        etCommand.setHint(isTamil ? "ஜார்விஸிடம் கேளுங்கள்..." : "Ask Jarvis AI...");
        chipBrief.setText(isTamil ? "காலை சுருக்கம்" : "Morning Brief");
        chipHealth.setText(isTamil ? "கணினி நிலை" : "System Health");
        chipSnap.setText(isTamil ? "திரைப்படம்" : "Screenshot");
        chipLocate.setText(isTamil ? "இடம் தேடு" : "Find Laptop");
        btnSnapScreen.setText(isTamil ? "படம் எடு" : "Snap");
        btnFullscreenScreen.setText(isTamil ? "முழு திரை" : "Fullscreen");
        btnExitFullscreen.setText(isTamil ? "வெளியேறு" : "Exit Full");
        tvQuickControlsTitle.setText(isTamil ? "திரை & ஒலி கட்டுப்பாடு" : "Display & Audio");
        tvVolumeLabel.setText((isTamil ? "ஒலி அளவு: " : "Volume: ") + sbVolume.getProgress() + "%");
        tvBrightnessLabel.setText((isTamil ? "திரை வெளிச்சம்: " : "Brightness: ") + sbBrightness.getProgress() + "%");

        Button btnPair = findViewById(R.id.btnPairToggle);
        if (btnPair != null) btnPair.setText(isTamil ? "இணை" : "Pair");
        if (!updateAvailable) {
            btnUpdatesTop.setText(isTamil ? "புதுப்பிப்பு" : "Updates");
        }
        Button btnSend = findViewById(R.id.btnSendCmd);
        if (btnSend != null) btnSend.setText(isTamil ? "அனுப்பு" : "SEND");
        Button btnFind = findViewById(R.id.btnFindLocation);
        if (btnFind != null) btnFind.setText(isTamil ? "இடம் கண்டுபிடி" : "Find Location");
        Button btnRing = findViewById(R.id.btnRingAlarm);
        if (btnRing != null) btnRing.setText(isTamil ? "அலாரம் அடி" : "Ring Alarm");
        Button btnStop = findViewById(R.id.btnStopAlarm);
        if (btnStop != null) btnStop.setText(isTamil ? "நிறுத்து" : "Stop");
        Button btnStartJ = findViewById(R.id.btnStartJarvisCloud);
        if (btnStartJ != null) btnStartJ.setText(isTamil ? "ஜார்விஸ் தொடங்கு" : "Start JARVIS");
        Button btnQ = findViewById(R.id.btnQueueCloudCmd);
        if (btnQ != null) btnQ.setText(isTamil ? "கட்டளை சேர்" : "Queue Command");
    }

    private void setScreenFullscreen(boolean full) {
        screenFullscreen = full;
        int vis = full ? View.GONE : View.VISIBLE;
        topAppBar.setVisibility(vis);
        topUtilityBar.setVisibility(vis);
        screenToolbar.setVisibility(vis);
        bottomNavView.setVisibility(vis);
        if (full) {
            updateBanner.setVisibility(View.GONE);
            tabScreen.setPadding(0, 0, 0, 0);
            btnExitFullscreen.setVisibility(View.VISIBLE);
        } else {
            int pad = (int) (12 * getResources().getDisplayMetrics().density);
            tabScreen.setPadding(pad, pad, pad, pad);
            btnExitFullscreen.setVisibility(View.GONE);
            if (updateAvailable) updateBanner.setVisibility(View.VISIBLE);
        }
        WindowInsetsControllerCompat ctrl = WindowCompat.getInsetsController(getWindow(), getWindow().getDecorView());
        if (ctrl != null) {
            if (full) {
                ctrl.setSystemBarsBehavior(WindowInsetsControllerCompat.BEHAVIOR_SHOW_TRANSIENT_BARS_BY_SWIPE);
                ctrl.hide(WindowInsetsCompat.Type.systemBars());
            } else {
                ctrl.show(WindowInsetsCompat.Type.systemBars());
            }
        }
        View root = findViewById(R.id.rootLayout);
        if (root != null) ViewCompat.requestApplyInsets(root);
    }

    @Override
    public void onConfigurationChanged(@NonNull Configuration newConfig) {
        super.onConfigurationChanged(newConfig);
        if (tabScreen.getVisibility() == View.VISIBLE) {
            setScreenFullscreen(newConfig.orientation == Configuration.ORIENTATION_LANDSCAPE);
        }
    }

    private void captureAndSaveScreenshot() {
        if (!client.hasSession() && !client.hasRelay()) {
            toast(isTamil ? "முதலில் லேப்டாப்புடன் இணையுங்கள்." : "Connect to your laptop first.");
            return;
        }
        toast(isTamil ? "திரைப்படம் எடுக்கப்படுகிறது..." : "Capturing laptop screenshot...");
        io.execute(() -> {
            try {
                byte[] jpg;
                if (client.hasSession()) {
                    jpg = client.downloadBytes("/api/remote/screenshot");
                } else {
                    JSONObject res = executeRelayCommandAndWait("SCREENSHOT", new JSONObject(), 15000);
                    String b64 = res.optString("image_b64", "");
                    if (b64.isEmpty()) throw new java.io.IOException("Empty screenshot");
                    jpg = android.util.Base64.decode(b64, android.util.Base64.DEFAULT);
                }
                File dir = getExternalFilesDir(Environment.DIRECTORY_PICTURES);
                if (dir == null) dir = getFilesDir();
                String fname = "jarvis_screen_" + System.currentTimeMillis() + ".jpg";
                File out = new File(dir, fname);
                try (FileOutputStream fos = new FileOutputStream(out)) {
                    fos.write(jpg);
                }
                Bitmap bmp = BitmapFactory.decodeByteArray(jpg, 0, jpg.length);
                ui.post(() -> {
                    ImageView iv = new ImageView(this);
                    iv.setImageBitmap(bmp);
                    iv.setAdjustViewBounds(true);
                    iv.setMaxHeight(720);
                    new AlertDialog.Builder(this)
                            .setTitle(isTamil ? "லேப்டாப் திரைப்படம்" : "Laptop Screenshot")
                            .setMessage((isTamil ? "சேமிக்கப்பட்டது: " : "Saved: ") + out.getName())
                            .setView(iv)
                            .setPositiveButton("OK", null)
                            .show();
                });
            } catch (Exception e) {
                toast((isTamil ? "பிழை: " : "Screenshot failed: ") + e.getMessage());
            }
        });
    }

    private void sendControlFast(String kind, int dx, int dy) {
        if (wsControl != null) {
            wsControl.send("{\"kind\":\"" + kind + "\",\"dx\":" + dx + ",\"dy\":" + dy + "}");
        }
    }

    private void sendControl(JSONObject obj) {
        if (wsControl != null) {
            wsControl.send(obj.toString());
        } else {
            sendInputJson(obj.toString());
        }
    }

    private void sendInputJson(String rawJson) {
        if (wsControl != null) {
            wsControl.send(rawJson);
            return;
        }
        io.execute(() -> {
            try {
                if (client.hasSession()) {
                    client.postJson("/api/remote/input", new JSONObject(rawJson));
                } else if (client.hasRelay()) {
                    client.relayPostJson("/api/relay/commands",
                            new JSONObject().put("kind", "REMOTE_INPUT").put("payload", new JSONObject(rawJson)));
                }
            } catch (Exception ignored) {}
        });
    }

    private void appendLog(String msg) {
        tvHudLog.append(msg + "\n");
        svLog.post(() -> svLog.fullScroll(View.FOCUS_DOWN));
    }

    private void toast(String msg) {
        ui.post(() -> Toast.makeText(this, msg, Toast.LENGTH_SHORT).show());
    }

    @Override
    protected void onDestroy() {
        super.onDestroy();
        ui.removeCallbacks(telemetryPoller);
        disconnectBluetooth();
        if (tts != null) {
            tts.stop();
            tts.shutdown();
        }
        stopPhoneMic();
        stopScreenStream();
        if (wsEvents != null) wsEvents.close(1000, "destroy");
        if (wsControl != null) wsControl.close(1000, "destroy");
        io.shutdownNow();
    }
}
