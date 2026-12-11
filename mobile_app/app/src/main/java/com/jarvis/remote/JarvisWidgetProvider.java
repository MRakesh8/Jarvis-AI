package com.jarvis.remote;

import android.app.PendingIntent;
import android.appwidget.AppWidgetManager;
import android.appwidget.AppWidgetProvider;
import android.content.Context;
import android.content.Intent;
import android.os.Handler;
import android.os.Looper;
import android.widget.RemoteViews;
import android.widget.Toast;

import org.json.JSONObject;

import java.util.concurrent.Executors;

public class JarvisWidgetProvider extends AppWidgetProvider {

    private static final String ACTION_WIDGET_CMD = "com.jarvis.remote.WIDGET_CMD";
    private static final String EXTRA_KIND = "kind";

    @Override
    public void onUpdate(Context context, AppWidgetManager appWidgetManager, int[] appWidgetIds) {
        for (int id : appWidgetIds) {
            RemoteViews views = new RemoteViews(context.getPackageName(), R.layout.widget_jarvis_quick);
            views.setOnClickPendingIntent(R.id.wBtnLock, makePending(context, "LOCK_LAPTOP", 1));
            views.setOnClickPendingIntent(R.id.wBtnFind, makePending(context, "FIND_LOCATION", 2));
            views.setOnClickPendingIntent(R.id.wBtnAlarm, makePending(context, "RING_ALARM", 3));
            appWidgetManager.updateAppWidget(id, views);
        }
    }

    private PendingIntent makePending(Context ctx, String kind, int reqCode) {
        Intent i = new Intent(ctx, JarvisWidgetProvider.class);
        i.setAction(ACTION_WIDGET_CMD);
        i.putExtra(EXTRA_KIND, kind);
        return PendingIntent.getBroadcast(
                ctx,
                reqCode,
                i,
                PendingIntent.FLAG_UPDATE_CURRENT | PendingIntent.FLAG_IMMUTABLE
        );
    }

    @Override
    public void onReceive(Context context, Intent intent) {
        super.onReceive(context, intent);
        if (!ACTION_WIDGET_CMD.equals(intent.getAction())) return;
        String kind = intent.getStringExtra(EXTRA_KIND);
        if (kind == null || kind.isEmpty()) return;

        JarvisClient client = new JarvisClient(context);
        if (!client.hasRelay()) {
            Intent open = new Intent(context, MainActivity.class);
            open.addFlags(Intent.FLAG_ACTIVITY_NEW_TASK);
            context.startActivity(open);
            return;
        }

        Handler ui = new Handler(Looper.getMainLooper());
        Executors.newSingleThreadExecutor().execute(() -> {
            try {
                JSONObject res = client.relayPostJson("/api/relay/commands",
                        new JSONObject().put("kind", kind).put("payload", new JSONObject()));
                String st = res.optString("status", "queued");
                ui.post(() -> Toast.makeText(context,
                        "JARVIS " + kind + ": " + st, Toast.LENGTH_SHORT).show());
            } catch (Exception e) {
                ui.post(() -> Toast.makeText(context,
                        "JARVIS Widget error: " + e.getMessage(), Toast.LENGTH_SHORT).show());
            }
        });
    }
}
