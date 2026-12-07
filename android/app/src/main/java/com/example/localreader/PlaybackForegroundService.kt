package com.example.localreader

import android.app.Service
import android.content.Intent
import android.os.Build
import android.os.IBinder

/**
 * 朗读期间的前台服务：只负责把媒体通知常驻，让 App 进程保持前台优先级。
 * 和 MainActivity 同一个进程，不新开进程、不额外吃内存；没有播放内容时不启动。
 * 系统拒绝提升（权限/机型限制）时 MainActivity 会自动退回原来的普通通知。
 */
class PlaybackForegroundService : Service() {

    override fun onBind(intent: Intent?): IBinder? = null

    override fun onStartCommand(intent: Intent?, flags: Int, startId: Int): Int {
        val notification = MainActivity.buildMediaNotification(applicationContext)
        try {
            if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.Q) {
                // Android 10+ 必须声明媒体播放类型，否则前台服务起不来
                startForeground(
                    MainActivity.MEDIA_NOTIFICATION_ID,
                    notification,
                    android.content.pm.ServiceInfo.FOREGROUND_SERVICE_TYPE_MEDIA_PLAYBACK
                )
            } else {
                @Suppress("DEPRECATION")
                startForeground(MainActivity.MEDIA_NOTIFICATION_ID, notification)
            }
        } catch (e: Exception) {
            // 起不来就自己停掉，避免留个空服务；MainActivity 侧有普通通知兜底
            stopSelf()
            return START_NOT_STICKY
        }
        return START_STICKY
    }
}
