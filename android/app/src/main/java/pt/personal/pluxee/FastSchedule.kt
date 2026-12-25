package pt.personal.pluxee

import android.app.AlarmManager
import android.app.PendingIntent
import android.content.BroadcastReceiver
import android.content.Context
import android.content.Intent
import android.os.Build
import android.os.PowerManager
import kotlinx.coroutines.CoroutineScope
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.SupervisorJob
import kotlinx.coroutines.launch
import kotlinx.coroutines.withTimeoutOrNull
import java.time.LocalTime
import java.time.ZonedDateTime

/** Frequent checks around meals, in phone time. WorkManager covers the rest of the day every 15 minutes. */
object MealHours {
    const val INTERVAL_MINUTES = 2L
    private val windows = listOf(LocalTime.of(11, 30) to LocalTime.of(15, 0), LocalTime.of(18, 30) to LocalTime.of(22, 30))
    fun nextCheck(now: ZonedDateTime): ZonedDateTime {
        val candidate = now.plusMinutes(INTERVAL_MINUTES)
        val time = candidate.toLocalTime()
        if (windows.any { (start, end) -> time >= start && time < end }) return candidate
        val start = windows.map { it.first }.firstOrNull { it > time }
        return if (start != null) candidate.with(start) else candidate.plusDays(1).with(windows.first().first)
    }
}

object FastSchedule {
    private fun intent(context: Context) = PendingIntent.getBroadcast(context, 0, Intent(context, FastCheckReceiver::class.java), PendingIntent.FLAG_UPDATE_CURRENT or PendingIntent.FLAG_IMMUTABLE)
    fun next(context: Context) {
        if (!SessionVault(context).alertsEnabled) return
        val alarms = context.getSystemService(AlarmManager::class.java)
        val at = MealHours.nextCheck(ZonedDateTime.now()).toInstant().toEpochMilli()
        if (Build.VERSION.SDK_INT < 31 || alarms.canScheduleExactAlarms()) alarms.setExactAndAllowWhileIdle(AlarmManager.RTC_WAKEUP, at, intent(context))
        else alarms.setAndAllowWhileIdle(AlarmManager.RTC_WAKEUP, at, intent(context))
    }
    fun cancel(context: Context) = context.getSystemService(AlarmManager::class.java).cancel(intent(context))
}

class FastCheckReceiver : BroadcastReceiver() {
    override fun onReceive(context: Context, intent: Intent) {
        val app = context.applicationContext
        val pending = goAsync()
        val wake = app.getSystemService(PowerManager::class.java).newWakeLock(PowerManager.PARTIAL_WAKE_LOCK, "pluxee:check")
        wake.acquire(55_000)
        scope.launch {
            try {
                // After a failure the chain stops; the next successful 15-minute check resumes it.
                val check = launch { if (BackgroundCheck.run(app) == CheckResult.OK) FastSchedule.next(app) }
                withTimeoutOrNull(50_000) { check.join() }
            } finally {
                if (wake.isHeld) wake.release()
                pending.finish()
            }
        }
    }
    private companion object { val scope = CoroutineScope(SupervisorJob() + Dispatchers.Default) }
}
