package pt.personal.pluxee

import android.content.Context
import com.google.android.gms.tasks.Tasks
import com.google.firebase.FirebaseApp
import com.google.firebase.FirebaseOptions
import com.google.firebase.messaging.FirebaseMessaging
import com.google.firebase.messaging.FirebaseMessagingService
import com.google.firebase.messaging.RemoteMessage
import okhttp3.MediaType.Companion.toMediaType
import okhttp3.OkHttpClient
import okhttp3.Request
import okhttp3.RequestBody.Companion.toRequestBody
import org.json.JSONObject
import java.util.concurrent.TimeUnit

/** The server polls Pluxee and wakes this app. Pushes carry no financial data. */
object RealtimeAlerts {
    private const val RESTART_TOPIC = "server-restarted"
    // A sleeping free-tier server can take about a minute to answer.
    private val client = OkHttpClient.Builder().connectTimeout(20, TimeUnit.SECONDS).readTimeout(75, TimeUnit.SECONDS).callTimeout(90, TimeUnit.SECONDS).followRedirects(false).build()
    val configured get() = BuildConfig.ALERTS_URL.startsWith("https://") && listOf(BuildConfig.FIREBASE_PROJECT_ID, BuildConfig.FIREBASE_APP_ID, BuildConfig.FIREBASE_API_KEY, BuildConfig.FIREBASE_SENDER_ID).all { it.isNotBlank() }

    fun initialize(context: Context) {
        if (!configured || FirebaseApp.getApps(context).isNotEmpty()) return
        FirebaseApp.initializeApp(context, FirebaseOptions.Builder().setProjectId(BuildConfig.FIREBASE_PROJECT_ID).setApplicationId(BuildConfig.FIREBASE_APP_ID).setApiKey(BuildConfig.FIREBASE_API_KEY).setGcmSenderId(BuildConfig.FIREBASE_SENDER_ID).build())
    }
    /** Blocking. False leaves the 15-minute checks as the only source of alerts. */
    fun register(account: Account): Boolean = configured && runCatching {
        val messaging = FirebaseMessaging.getInstance()
        val token = Tasks.await(messaging.token, 30, TimeUnit.SECONDS)
        Tasks.await(messaging.subscribeToTopic(RESTART_TOPIC), 30, TimeUnit.SECONDS)
        post("/api/alerts/register", JSONObject().put("session", account.sessionId).put("benefit", account.benefitId).put("token", token))
    }.getOrDefault(false)
    /** Blocking, best effort. Deleting the token also makes the server forget a session it could not be told about. */
    fun unregister(account: Account) {
        if (!configured) return
        runCatching { Tasks.await(FirebaseMessaging.getInstance().deleteToken(), 30, TimeUnit.SECONDS) }
        runCatching { post("/api/alerts/unregister", JSONObject().put("session", account.sessionId)) }
    }
    private fun post(path: String, body: JSONObject): Boolean =
        client.newCall(Request.Builder().url(BuildConfig.ALERTS_URL + path).post(body.toString().toRequestBody("application/json; charset=utf-8".toMediaType())).build()).execute().use { it.isSuccessful }
}

class AlertPushService : FirebaseMessagingService() {
    // Every kind (movement, expired, register) needs the same thing: check Pluxee, then renew the registration.
    override fun onMessageReceived(message: RemoteMessage) = NotificationSchedule.checkNow(applicationContext)
    override fun onNewToken(token: String) = NotificationSchedule.checkNow(applicationContext)
}
