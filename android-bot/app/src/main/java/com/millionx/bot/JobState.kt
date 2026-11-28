package com.millionx.bot

import kotlinx.coroutines.flow.MutableStateFlow
import kotlinx.coroutines.flow.StateFlow
import org.json.JSONObject

data class JobUi(
    val running: Boolean = false,
    val job: String = "",
    val startedAt: Long = 0,
    val results: Map<String, JSONObject> = emptyMap(),
)

/** One job at a time (the Python side also holds the bot's single-instance lock). */
object JobState {
    private val _ui = MutableStateFlow(JobUi())
    val ui: StateFlow<JobUi> = _ui

    @Synchronized
    fun tryStart(job: String): Boolean {
        if (_ui.value.running) return false
        _ui.value = _ui.value.copy(running = true, job = job, startedAt = System.currentTimeMillis())
        return true
    }

    @Synchronized
    fun finish(job: String, resultJson: String) {
        val r = try { JSONObject(resultJson) } catch (e: Exception) {
            JSONObject().put("ok", false).put("error", "neispravan odgovor: $resultJson")
        }
        _ui.value = _ui.value.copy(running = false, results = _ui.value.results + (job to r))
    }
}
