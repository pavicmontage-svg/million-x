package ai.quanttitan.app

import android.content.Context
import android.net.Uri
import android.os.StatFs
import android.provider.OpenableColumns
import com.google.ai.edge.litertlm.Backend
import com.google.ai.edge.litertlm.Content
import com.google.ai.edge.litertlm.Contents
import com.google.ai.edge.litertlm.ConversationConfig
import com.google.ai.edge.litertlm.Engine
import com.google.ai.edge.litertlm.EngineConfig
import com.google.ai.edge.litertlm.SamplerConfig
import org.json.JSONObject
import java.io.File
import java.util.concurrent.Executors
import java.util.concurrent.TimeUnit

/**
 * On-device Gemma (.litertlm) through Google's LiteRT-LM runtime.
 *
 * The Python backend reaches this object through Chaquopy (`jclass("ai.quanttitan.app.LocalLlm")`), so every
 * entry point used from Python is @JvmStatic and exchanges only strings and numbers. The model file chosen by
 * the user is copied once into app-private storage (LiteRT-LM needs a file path); nothing leaves the phone.
 * One generation runs at a time; the engine is freed after an idle period to give memory back to the system.
 */
object LocalLlm {
    private lateinit var app: Context
    @Volatile private var engine: Engine? = null
    @Volatile private var loadedBackend = ""
    @Volatile private var state = "no_model"  // no_model | copying | idle | loading | ready | generating | error
    @Volatile private var progress = 0.0
    @Volatile private var error = ""
    @Volatile private var lastUse = 0L
    @Volatile private var idleMinutes = 10
    private val lock = Any()
    private val io = Executors.newSingleThreadExecutor()
    private val timer = Executors.newSingleThreadScheduledExecutor()

    @Synchronized
    fun init(ctx: Context) {
        if (::app.isInitialized) return
        app = ctx.applicationContext
        state = if (modelFile().exists()) "idle" else "no_model"
        timer.scheduleWithFixedDelay({ idleCheck() }, 1, 1, TimeUnit.MINUTES)
    }

    private fun dir() = File(app.filesDir, "models").apply { mkdirs() }
    private fun modelFile() = File(dir(), "model.litertlm")
    private fun nameFile() = File(dir(), "model.name")

    @JvmStatic
    fun status(): String {
        if (!::app.isInitialized) return JSONObject().put("state", "uninitialized").put("model_present", false).toString()
        val f = modelFile()
        return JSONObject()
            .put("state", state)
            .put("progress", progress)
            .put("error", error)
            .put("model_present", f.exists() && state != "copying")
            .put("size_mb", f.length() / 1_048_576)
            .put("model_name", if (nameFile().exists()) nameFile().readText() else "gemma")
            .put("loaded", engine != null)
            .put("backend", loadedBackend)
            .put("idle_unload_min", idleMinutes)
            .put("free_storage_mb", StatFs(app.filesDir.path).availableBytes / 1_048_576)
            .toString()
    }

    @JvmStatic
    fun setIdleUnloadMinutes(minutes: Int) {
        idleMinutes = minutes
    }

    @JvmStatic
    fun load(backend: String) {
        synchronized(lock) { ensureEngine(backend) }
    }

    @JvmStatic
    fun unload() {
        synchronized(lock) {
            engine?.close()
            engine = null
            loadedBackend = ""
            state = if (modelFile().exists()) "idle" else "no_model"
        }
    }

    @JvmStatic
    fun deleteModel() {
        unload()
        synchronized(lock) {
            modelFile().delete()
            nameFile().delete()
            File(dir(), "model.part").delete()
            state = "no_model"
            error = ""
        }
    }

    private fun ensureEngine(backend: String): Engine {
        engine?.let {
            if (loadedBackend == backend || (backend == "gpu" && loadedBackend == "cpu-fallback")) return it
            it.close()
            engine = null
        }
        val f = modelFile()
        if (!f.exists()) throw IllegalStateException("model nije uvezen u aplikaciju")
        state = "loading"
        error = ""
        fun build(b: Backend): Engine =
            Engine(EngineConfig(modelPath = f.path, backend = b, maxNumTokens = 8192, cacheDir = app.cacheDir.path))
                .also { it.initialize() }
        var used = backend
        val e = try {
            build(if (backend == "gpu") Backend.GPU() else Backend.CPU())
        } catch (t: Throwable) {
            if (backend != "gpu") {
                state = "error"; error = "učitavanje modela nije uspjelo: ${t.message ?: t}"
                throw RuntimeException(error, t)
            }
            used = "cpu-fallback"  // GPU not available on this phone: use the CPU
            try {
                build(Backend.CPU())
            } catch (t2: Throwable) {
                state = "error"; error = "učitavanje modela nije uspjelo: ${t2.message ?: t2}"
                throw RuntimeException(error, t2)
            }
        }
        engine = e
        loadedBackend = used
        state = "ready"
        lastUse = System.currentTimeMillis()
        return e
    }

    @JvmStatic
    fun generate(system: String, prompt: String, maxTokens: Int, temperature: Double, backend: String): String {
        synchronized(lock) {
            val e = ensureEngine(backend)
            state = "generating"
            try {
                val cfg = ConversationConfig(
                    systemInstruction = Contents.of(system),
                    samplerConfig = SamplerConfig(topK = 40, topP = 0.95, temperature = temperature),
                    maxOutputToken = maxTokens,
                )
                return e.createConversation(cfg).use { conv ->
                    val msg = conv.sendMessage(prompt)
                    msg.contents.contents.filterIsInstance<Content.Text>().joinToString("") { it.text }
                }
            } catch (t: Throwable) {
                error = t.message ?: t.toString()
                throw RuntimeException(error, t)
            } finally {
                state = "ready"
                lastUse = System.currentTimeMillis()
            }
        }
    }

    private fun idleCheck() {
        val m = idleMinutes
        if (m <= 0 || engine == null || state != "ready") return
        if (System.currentTimeMillis() - lastUse > m * 60_000L) unload()
    }

    /** Copies the model the user picked (Storage Access Framework) into app-private storage, with progress. */
    fun importModel(ctx: Context, uri: Uri) {
        init(ctx)
        io.execute {
            val tmp = File(dir(), "model.part")
            try {
                state = "copying"; progress = 0.0; error = ""
                var name = "model.litertlm"
                var size = -1L
                ctx.contentResolver.query(uri, null, null, null, null)?.use { c ->
                    if (c.moveToFirst()) {
                        val ni = c.getColumnIndex(OpenableColumns.DISPLAY_NAME)
                        val si = c.getColumnIndex(OpenableColumns.SIZE)
                        if (ni >= 0) name = c.getString(ni) ?: name
                        if (si >= 0 && !c.isNull(si)) size = c.getLong(si)
                    }
                }
                val free = StatFs(dir().path).availableBytes
                if (size > 0 && free < size + 300L * 1_048_576) {
                    throw IllegalStateException("nema dovoljno prostora: treba ${size / 1_048_576 + 300} MB, slobodno ${free / 1_048_576} MB")
                }
                synchronized(lock) { engine?.close(); engine = null; loadedBackend = "" }
                val input = ctx.contentResolver.openInputStream(uri) ?: throw IllegalStateException("datoteka se ne može otvoriti")
                input.use { inp ->
                    tmp.outputStream().use { out ->
                        val buf = ByteArray(1 shl 20)
                        var total = 0L
                        while (true) {
                            val n = inp.read(buf)
                            if (n <= 0) break
                            out.write(buf, 0, n)
                            total += n
                            if (size > 0) progress = total.toDouble() / size
                        }
                    }
                }
                if (tmp.length() < 50L * 1_048_576) throw IllegalStateException("datoteka je premala za jezični model (${tmp.length() / 1_048_576} MB)")
                synchronized(lock) {
                    modelFile().delete()
                    if (!tmp.renameTo(modelFile())) throw IllegalStateException("spremanje modela nije uspjelo")
                    nameFile().writeText(name)
                }
                progress = 1.0
                state = "idle"
            } catch (t: Throwable) {
                tmp.delete()
                error = t.message ?: t.toString()
                state = if (modelFile().exists()) "idle" else "no_model"
            }
        }
    }
}
