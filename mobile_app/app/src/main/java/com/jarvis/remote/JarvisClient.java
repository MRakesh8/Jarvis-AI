package com.jarvis.remote;

import android.content.Context;
import android.content.SharedPreferences;

import org.json.JSONObject;

import java.io.IOException;
import java.security.MessageDigest;
import java.security.SecureRandom;
import java.security.cert.CertificateException;
import java.security.cert.X509Certificate;
import java.util.concurrent.TimeUnit;

import javax.net.ssl.SSLContext;
import javax.net.ssl.TrustManager;
import javax.net.ssl.X509TrustManager;

import okhttp3.MediaType;
import okhttp3.MultipartBody;
import okhttp3.OkHttpClient;
import okhttp3.Request;
import okhttp3.RequestBody;
import okhttp3.Response;
import okhttp3.WebSocket;
import okhttp3.WebSocketListener;

public class JarvisClient {
    private static final MediaType JSON_MT = MediaType.get("application/json; charset=utf-8");
    private static final String PREFS = "jarvis_remote_prefs";

    private final SharedPreferences prefs;
    private OkHttpClient http;
    private final OkHttpClient relayHttp;
    private String baseUrl = "";
    private String token = "";
    private String deviceToken = "";
    private String relayUrl = "";
    private String relaySecret = "";

    public JarvisClient(Context ctx) {
        this.prefs = ctx.getSharedPreferences(PREFS, Context.MODE_PRIVATE);
        this.baseUrl = prefs.getString("base_url", "");
        this.token = prefs.getString("token", "");
        this.deviceToken = prefs.getString("device_token", "");
        this.relayUrl = prefs.getString("relay_url", "");
        this.relaySecret = prefs.getString("relay_secret", "");
        if (this.relayUrl.isEmpty() && !BuildConfig.DEFAULT_RELAY_URL.isEmpty()) {
            this.relayUrl = normalizeUrl(BuildConfig.DEFAULT_RELAY_URL);
        }
        if (this.relaySecret.isEmpty() && !BuildConfig.DEFAULT_RELAY_SECRET.isEmpty()) {
            this.relaySecret = BuildConfig.DEFAULT_RELAY_SECRET;
        }
        this.relayHttp = new OkHttpClient.Builder()
                .connectTimeout(10, TimeUnit.SECONDS)
                .readTimeout(20, TimeUnit.SECONDS)
                .writeTimeout(20, TimeUnit.SECONDS)
                .build();
        rebuildHttp(prefs.getBoolean("trust_self_signed", true));
    }

    public String getBaseUrl() { return baseUrl; }
    public String getToken() { return token; }
    public String getDeviceToken() { return deviceToken; }
    public boolean hasSession() { return !baseUrl.isEmpty() && !token.isEmpty(); }
    public boolean hasDeviceToken() { return !deviceToken.isEmpty(); }

    public void saveDeviceToken(String devTok) {
        this.deviceToken = devTok == null ? "" : devTok.trim();
        prefs.edit().putString("device_token", this.deviceToken).apply();
    }
    public String getRelayUrl() { return relayUrl; }
    public String getRelaySecret() { return relaySecret; }
    public boolean hasRelay() { return !relayUrl.isEmpty() && !relaySecret.isEmpty(); }

    public void saveRelay(String url, String secret) {
        this.relayUrl = normalizeUrl(url);
        this.relaySecret = secret == null ? "" : secret.trim();
        prefs.edit()
                .putString("relay_url", this.relayUrl)
                .putString("relay_secret", this.relaySecret)
                .apply();
    }

    public void saveSession(String url, String tok, boolean trustSelfSigned) {
        this.baseUrl = normalizeUrl(url);
        this.token = tok;
        prefs.edit()
                .putString("base_url", this.baseUrl)
                .putString("token", tok)
                .putBoolean("trust_self_signed", trustSelfSigned)
                .apply();
        rebuildHttp(trustSelfSigned);
    }

    public void clearPinnedCert() {
        prefs.edit().remove("pinned_cert_sha256").apply();
    }

    private String normalizeUrl(String raw) {
        String s = raw == null ? "" : raw.trim();
        while (s.endsWith("/")) s = s.substring(0, s.length() - 1);
        if (!s.startsWith("http://") && !s.startsWith("https://")) {
            if (s.endsWith(":8000") || s.contains(":8000/")) {
                s = "http://" + s;
            } else {
                s = "https://" + s;
            }
        }
        try {
            android.net.Uri u = android.net.Uri.parse(s);
            if (u.getScheme() != null && u.getHost() != null) {
                int port = u.getPort();
                return u.getScheme() + "://" + u.getHost() + (port > 0 ? ":" + port : "");
            }
        } catch (Exception ignored) {}
        return s;
    }

    private void rebuildHttp(boolean trustSelfSigned) {
        OkHttpClient.Builder b = new OkHttpClient.Builder()
                .connectTimeout(6, TimeUnit.SECONDS)
                .readTimeout(15, TimeUnit.SECONDS)
                .writeTimeout(15, TimeUnit.SECONDS);

        if (trustSelfSigned) {
            try {
                X509TrustManager tm = new X509TrustManager() {
                    @Override
                    public void checkClientTrusted(X509Certificate[] chain, String authType) {}

                    @Override
                    public void checkServerTrusted(X509Certificate[] chain, String authType) throws CertificateException {
                        if (chain == null || chain.length == 0) {
                            throw new CertificateException("Empty server certificate chain");
                        }
                        try {
                            MessageDigest md = MessageDigest.getInstance("SHA-256");
                            byte[] dig = md.digest(chain[0].getEncoded());
                            StringBuilder sb = new StringBuilder();
                            for (byte x : dig) sb.append(String.format("%02x", x));
                            String fp = sb.toString();
                            String pinned = prefs.getString("pinned_cert_sha256", "");
                            if (pinned.isEmpty()) {
                                prefs.edit().putString("pinned_cert_sha256", fp).apply();
                            } else if (!pinned.equals(fp)) {
                                throw new CertificateException("Server certificate fingerprint changed!");
                            }
                        } catch (CertificateException ce) {
                            throw ce;
                        } catch (Exception e) {
                            throw new CertificateException(e);
                        }
                    }

                    @Override
                    public X509Certificate[] getAcceptedIssuers() { return new X509Certificate[0]; }
                };
                SSLContext sc = SSLContext.getInstance("TLS");
                sc.init(null, new TrustManager[]{tm}, new SecureRandom());
                b.sslSocketFactory(sc.getSocketFactory(), tm);
                b.hostnameVerifier((hostname, session) -> true);
            } catch (Exception ignored) {}
        }
        this.http = b.build();
    }

    public JSONObject pair(String url, String pairingKey, boolean trustSelfSigned) throws Exception {
        String norm = normalizeUrl(url);
        clearPinnedCert();
        rebuildHttp(trustSelfSigned);
        JSONObject payload = new JSONObject();
        payload.put("pin", pairingKey.trim().toUpperCase());
        Request req = new Request.Builder()
                .url(norm + "/login")
                .post(RequestBody.create(payload.toString(), JSON_MT))
                .build();
        try (Response res = http.newCall(req).execute()) {
            String body = res.body() != null ? res.body().string() : "{}";
            JSONObject obj = new JSONObject(body);
            if (!res.isSuccessful() || !obj.optBoolean("ok", false)) {
                throw new IOException(obj.optString("error", "Pairing failed (" + res.code() + ")"));
            }
            String tok = obj.getString("token");
            String devTok = obj.optString("device_token", "");
            if (!devTok.isEmpty()) {
                this.deviceToken = devTok;
                prefs.edit().putString("device_token", devTok).apply();
            }
            saveSession(norm, tok, trustSelfSigned);
            return obj;
        }
    }

    public boolean autoReconnectWithDeviceToken(String candidateUrl) {
        if (deviceToken.isEmpty() || candidateUrl == null || candidateUrl.trim().isEmpty()) {
            return false;
        }
        String norm = normalizeUrl(candidateUrl);
        boolean trust = prefs.getBoolean("trust_self_signed", true);
        for (int attempt = 0; attempt < 2; attempt++) {
            try {
                JSONObject payload = new JSONObject().put("device_token", deviceToken);
                Request req = new Request.Builder()
                        .url(norm + "/api/device-login")
                        .post(RequestBody.create(payload.toString(), JSON_MT))
                        .build();
                try (Response res = http.newCall(req).execute()) {
                    if (!res.isSuccessful() || res.body() == null) return false;
                    JSONObject obj = new JSONObject(res.body().string());
                    if (!obj.optBoolean("ok", false)) return false;
                    String tok = obj.optString("token", "");
                    if (tok.isEmpty()) return false;
                    saveSession(norm, tok, trust);
                    return true;
                }
            } catch (javax.net.ssl.SSLException e) {
                if (attempt == 0 && trust) {
                    clearPinnedCert();
                    rebuildHttp(true);
                    continue;
                }
                return false;
            } catch (Exception e) {
                return false;
            }
        }
        return false;
    }

    public JSONObject getJson(String path) throws Exception {
        Request req = new Request.Builder()
                .url(baseUrl + path)
                .header("Authorization", "Bearer " + token)
                .get()
                .build();
        try (Response res = http.newCall(req).execute()) {
            String body = res.body() != null ? res.body().string() : "{}";
            if (!res.isSuccessful()) {
                throw new IOException("HTTP " + res.code() + ": " + body);
            }
            return new JSONObject(body);
        }
    }

    public JSONObject postJson(String path, JSONObject payload) throws Exception {
        Request req = new Request.Builder()
                .url(baseUrl + path)
                .header("Authorization", "Bearer " + token)
                .post(RequestBody.create(payload.toString(), JSON_MT))
                .build();
        try (Response res = http.newCall(req).execute()) {
            String body = res.body() != null ? res.body().string() : "{}";
            JSONObject obj = new JSONObject(body);
            if (!res.isSuccessful()) {
                throw new IOException(obj.optString("error", "HTTP " + res.code()));
            }
            return obj;
        }
    }

    public interface DownloadProgressListener {
        void onProgress(long bytesRead, long totalBytes);
    }

    public byte[] downloadBytes(String path) throws Exception {
        return downloadBytesWithProgress(path, null);
    }

    public byte[] downloadBytesWithProgress(String path, DownloadProgressListener listener) throws Exception {
        Request req = new Request.Builder()
                .url(baseUrl + path)
                .header("Authorization", "Bearer " + token)
                .get()
                .build();
        try (Response res = http.newCall(req).execute()) {
            if (!res.isSuccessful() || res.body() == null) {
                throw new IOException("Download failed (" + res.code() + ")");
            }
            long total = res.body().contentLength();
            try (java.io.InputStream in = res.body().byteStream();
                 java.io.ByteArrayOutputStream out = new java.io.ByteArrayOutputStream()) {
                byte[] buf = new byte[32768];
                long readSum = 0;
                int n;
                while ((n = in.read(buf)) != -1) {
                    out.write(buf, 0, n);
                    readSum += n;
                    if (listener != null) listener.onProgress(readSum, total);
                }
                return out.toByteArray();
            }
        }
    }

    public JSONObject uploadFile(String fileName, byte[] data) throws Exception {
        RequestBody fileBody = RequestBody.create(data, MediaType.parse("application/octet-stream"));
        MultipartBody body = new MultipartBody.Builder()
                .setType(MultipartBody.FORM)
                .addFormDataPart("file", fileName, fileBody)
                .build();
        Request req = new Request.Builder()
                .url(baseUrl + "/api/upload")
                .header("Authorization", "Bearer " + token)
                .post(body)
                .build();
        try (Response res = http.newCall(req).execute()) {
            String resp = res.body() != null ? res.body().string() : "{}";
            JSONObject obj = new JSONObject(resp);
            if (!res.isSuccessful()) {
                throw new IOException(obj.optString("error", "Upload failed (" + res.code() + ")"));
            }
            return obj;
        }
    }

    public WebSocket connectWs(String wsPathAndQuery, WebSocketListener listener) {
        String wsBase = baseUrl.replaceFirst("^https://", "wss://").replaceFirst("^http://", "ws://");
        Request req = new Request.Builder().url(wsBase + wsPathAndQuery).build();
        return http.newWebSocket(req, listener);
    }

    public JSONObject relayGetJson(String path) throws Exception {
        Request req = new Request.Builder()
                .url(relayUrl + path)
                .header("Authorization", "Bearer " + relaySecret)
                .get()
                .build();
        try (Response res = relayHttp.newCall(req).execute()) {
            String body = res.body() != null ? res.body().string() : "{}";
            if (!res.isSuccessful()) {
                throw new IOException("Relay HTTP " + res.code() + ": " + body);
            }
            return new JSONObject(body);
        }
    }

    public JSONObject relayPostJson(String path, JSONObject payload) throws Exception {
        Request req = new Request.Builder()
                .url(relayUrl + path)
                .header("Authorization", "Bearer " + relaySecret)
                .post(RequestBody.create(payload.toString(), JSON_MT))
                .build();
        try (Response res = relayHttp.newCall(req).execute()) {
            String body = res.body() != null ? res.body().string() : "{}";
            JSONObject obj = new JSONObject(body);
            if (!res.isSuccessful()) {
                throw new IOException(obj.optString("error", "Relay HTTP " + res.code()));
            }
            return obj;
        }
    }

    public byte[] relayDownloadBytesWithProgress(String path, DownloadProgressListener listener) throws Exception {
        Request req = new Request.Builder()
                .url(relayUrl + path)
                .header("Authorization", "Bearer " + relaySecret)
                .get()
                .build();
        try (Response res = relayHttp.newCall(req).execute()) {
            if (!res.isSuccessful() || res.body() == null) {
                throw new IOException("Relay download failed (" + res.code() + ")");
            }
            long total = res.body().contentLength();
            try (java.io.InputStream in = res.body().byteStream();
                 java.io.ByteArrayOutputStream out = new java.io.ByteArrayOutputStream()) {
                byte[] buf = new byte[32768];
                long readSum = 0;
                int n;
                while ((n = in.read(buf)) != -1) {
                    out.write(buf, 0, n);
                    readSum += n;
                    if (listener != null) listener.onProgress(readSum, total);
                }
                return out.toByteArray();
            }
        }
    }

    public WebSocket connectRelayWs(String wsPath, WebSocketListener listener) {
        String wsBase = relayUrl.replaceFirst("^https://", "wss://").replaceFirst("^http://", "ws://");
        Request req = new Request.Builder()
                .url(wsBase + wsPath + "?token=" + android.net.Uri.encode(relaySecret))
                .build();
        return relayHttp.newWebSocket(req, listener);
    }
}
