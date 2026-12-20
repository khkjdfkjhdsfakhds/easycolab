package app.easycolab.studio

import android.Manifest
import android.app.Notification
import android.app.NotificationChannel
import android.app.NotificationManager
import android.app.PendingIntent
import android.content.Context
import android.content.Intent
import android.content.pm.PackageManager
import android.os.Build
import androidx.core.app.NotificationCompat
import androidx.core.app.NotificationManagerCompat
import androidx.core.content.ContextCompat

object GpuNotificationHelper {
    const val CHANNEL_ID = "easycolab_gpu_allocated"
    const val NOTIFICATION_ID_GPU_ALLOCATED = 20261125

    fun ensureChannel(context: Context) {
        if (Build.VERSION.SDK_INT < Build.VERSION_CODES.O) return
        val manager = context.getSystemService(Context.NOTIFICATION_SERVICE) as? NotificationManager ?: return
        val existing = manager.getNotificationChannel(CHANNEL_ID)
        if (existing != null) return

        val channel = NotificationChannel(
            CHANNEL_ID,
            L("显卡申请成功提醒", "GPU Allocation Alerts"),
            NotificationManager.IMPORTANCE_HIGH
        ).apply {
            description = L(
                "申请到云端 Colab GPU 实例时立即弹出横幅提醒",
                "Heads-up notification immediately when a Colab GPU runtime is allocated"
            )
            enableVibration(true)
            enableLights(true)
            lockscreenVisibility = Notification.VISIBILITY_PUBLIC
        }
        manager.createNotificationChannel(channel)
    }

    fun hasPermission(context: Context): Boolean {
        if (Build.VERSION.SDK_INT < Build.VERSION_CODES.TIRAMISU) return true
        return ContextCompat.checkSelfPermission(
            context,
            Manifest.permission.POST_NOTIFICATIONS
        ) == PackageManager.PERMISSION_GRANTED
    }

    fun showGpuAllocatedNotification(
        context: Context,
        gpuLabel: String,
        endpoint: String,
        round: Int?
    ) {
        ensureChannel(context)
        if (!hasPermission(context)) return

        val shortTag = endpoint.trim().takeLast(6)
        val tagSuffix = if (shortTag.isNotEmpty()) " (#$shortTag)" else ""
        val cleanGpu = gpuLabel.trim().ifEmpty { "Colab GPU" }
        val title = L("已申请到云端显卡", "Cloud GPU Allocated")
        val body = if (round != null && round > 1) {
            L(
                "第 $round 轮已分配 $cleanGpu$tagSuffix，已开始计费并正在启动服务。",
                "Round $round: $cleanGpu$tagSuffix allocated. Billing started; booting server."
            )
        } else {
            L(
                "已分配 $cleanGpu$tagSuffix，已开始计费并正在启动服务。",
                "$cleanGpu$tagSuffix allocated. Billing started; booting server."
            )
        }

        val launchIntent = Intent(context, MainActivity::class.java).apply {
            flags = Intent.FLAG_ACTIVITY_SINGLE_TOP or Intent.FLAG_ACTIVITY_CLEAR_TOP
        }
        val pendingIntent = PendingIntent.getActivity(
            context,
            NOTIFICATION_ID_GPU_ALLOCATED,
            launchIntent,
            PendingIntent.FLAG_UPDATE_CURRENT or PendingIntent.FLAG_IMMUTABLE
        )

        val notification = NotificationCompat.Builder(context, CHANNEL_ID)
            .setSmallIcon(R.mipmap.ic_launcher)
            .setContentTitle(title)
            .setContentText(body)
            .setStyle(NotificationCompat.BigTextStyle().bigText(body))
            .setPriority(NotificationCompat.PRIORITY_HIGH)
            .setCategory(NotificationCompat.CATEGORY_ALARM)
            .setDefaults(NotificationCompat.DEFAULT_ALL)
            .setVisibility(NotificationCompat.VISIBILITY_PUBLIC)
            .setAutoCancel(true)
            .setContentIntent(pendingIntent)
            .build()

        try {
            NotificationManagerCompat.from(context).notify(NOTIFICATION_ID_GPU_ALLOCATED, notification)
        } catch (_: SecurityException) {
        }
    }
}
