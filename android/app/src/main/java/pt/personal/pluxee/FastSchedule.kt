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
import java.time.LocalDate
import java.time.YearMonth
import java.time.temporal.ChronoUnit
import kotlin.math.abs

/** Learns from each person's own history when their employer usually tops up the card. */
object TopUps {
    fun isTopUp(tx: Movement) = !tx.rejected && tx.amount > 0 && (tx.amount > 50 || "carregamento" in (tx.merchant + tx.rawDescription).lowercase())
    /** True near the usual day of the month, until this month's top-up arrives. */
    fun expected(today: LocalDate, movements: List<Movement>): Boolean {
        val days = movements.filter(::isTopUp).mapNotNull { parseDay(it.date) }
        if (days.any { it > today.minusDays(10) }) return false
        return days.filter { it > today.minusMonths(4) }.any { past ->
            // Compare with that day in the previous, current and next month, so month ends work.
            (-1L..1L).any { offset ->
                val month = YearMonth.from(today).plusMonths(offset)
                abs(ChronoUnit.DAYS.between(month.atDay(minOf(past.dayOfMonth, month.lengthOfMonth())), today)) <= 3
            }
        }
    }
}

object FastSchedule {
    private fun intent(context: Context) = PendingIntent.getBroadcast(context, 0, Intent(context, FastCheckReceiver::class.java), PendingIntent.FLAG_UPDATE_CURRENT or PendingIntent.FLAG_IMMUTABLE)
    fun next(context: Context) {
        val vault = SessionVault(context)
        val history = runCatching {
            vault.backgroundAccount()?.let { vault.readRecord(it) }?.optJSONObject("snapshot")?.let { Snapshot.fromJson(it).movements }
        }.getOrNull().orEmpty()
        if (!vault.alertsEnabled) return
        val alarms = context.getSystemService(AlarmManager::class.java)
        val at = System.currentTimeMillis() + (if (TopUps.expected(LocalDate.now(), history)) 5 else 15) * 60_000L
        // Exact timing needs no permission once the person has chosen unrestricted battery use.
        val exact = context.getSystemService(PowerManager::class.java).isIgnoringBatteryOptimizations(context.packageName) && exactAllowed(alarms)
        try {
            if (exact) { alarms.setExactAndAllowWhileIdle(AlarmManager.RTC_WAKEUP, at, intent(context)); return }
        } catch (_: SecurityException) { /* Fall back to approximate timing. */ }
        alarms.setAndAllowWhileIdle(AlarmManager.RTC_WAKEUP, at, intent(context))
    }
    private fun exactAllowed(alarms: AlarmManager) = Build.VERSION.SDK_INT < 31 || alarms.canScheduleExactAlarms()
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
                // After a failure the alarms stop; the next successful 15-minute check resumes it.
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
