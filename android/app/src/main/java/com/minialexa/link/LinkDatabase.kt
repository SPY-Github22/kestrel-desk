package com.minialexa.link

import android.content.ContentValues
import android.content.Context
import android.database.sqlite.SQLiteDatabase
import android.database.sqlite.SQLiteOpenHelper
import android.security.keystore.KeyGenParameterSpec
import android.security.keystore.KeyProperties
import org.json.JSONArray
import org.json.JSONObject
import java.security.KeyStore
import javax.crypto.Cipher
import javax.crypto.KeyGenerator
import javax.crypto.SecretKey
import javax.crypto.spec.GCMParameterSpec

internal data class QueuedLinkTask(val number: Long, val opId: String, val target: String, val deadline: Long, val actions: JSONArray, val state: String)

internal class LinkDatabase(context: Context) : SQLiteOpenHelper(context, "kestrel-link.db", null, 1) {
    override fun onCreate(database: SQLiteDatabase) {
        database.execSQL("""CREATE TABLE tasks (
            number INTEGER PRIMARY KEY AUTOINCREMENT, op_id TEXT UNIQUE NOT NULL, target TEXT NOT NULL,
            deadline INTEGER NOT NULL, state TEXT NOT NULL, actions BLOB NOT NULL, outcome BLOB
        )""")
        database.execSQL("""CREATE TABLE receipts (
            peer TEXT NOT NULL, op_id TEXT NOT NULL, hash TEXT NOT NULL, expires INTEGER NOT NULL,
            response BLOB NOT NULL, PRIMARY KEY(peer, op_id)
        )""")
        database.execSQL("CREATE TABLE audit (at INTEGER NOT NULL, peer TEXT NOT NULL, action TEXT NOT NULL, outcome TEXT NOT NULL)")
    }

    override fun onUpgrade(database: SQLiteDatabase, oldVersion: Int, newVersion: Int) = error("Unsupported link database migration")

    private val key: SecretKey by lazy {
        val alias = "kestrel-link-database"
        val store = KeyStore.getInstance("AndroidKeyStore").apply { load(null) }
        store.getKey(alias, null) as? SecretKey ?: KeyGenerator.getInstance(KeyProperties.KEY_ALGORITHM_AES, "AndroidKeyStore").run {
            init(KeyGenParameterSpec.Builder(alias, KeyProperties.PURPOSE_ENCRYPT or KeyProperties.PURPOSE_DECRYPT)
                .setBlockModes(KeyProperties.BLOCK_MODE_GCM).setEncryptionPaddings(KeyProperties.ENCRYPTION_PADDING_NONE).build())
            generateKey()
        }
    }

    private fun encrypt(text: String): ByteArray {
        val cipher = Cipher.getInstance("AES/GCM/NoPadding")
        cipher.init(Cipher.ENCRYPT_MODE, key)
        require(cipher.iv.size == 12)
        return cipher.iv + cipher.doFinal(text.toByteArray(Charsets.UTF_8))
    }

    private fun decrypt(encrypted: ByteArray): String {
        val cipher = Cipher.getInstance("AES/GCM/NoPadding")
        cipher.init(Cipher.DECRYPT_MODE, key, GCMParameterSpec(128, encrypted.copyOfRange(0, 12)))
        return cipher.doFinal(encrypted, 12, encrypted.size - 12).toString(Charsets.UTF_8)
    }

    @Synchronized fun enqueue(target: String, actions: JSONArray, deadline: Long, operation: String = linkOpId()): Long {
        val now = System.currentTimeMillis() / 1000
        require(deadline > now && deadline - now <= 604_800) { "Choose a task deadline within seven days." }
        expire()
        val database = writableDatabase
        database.rawQuery("SELECT count(*) FROM tasks WHERE state IN ('queued', 'sending', 'awaiting_confirmation')", null).use {
            check(it.moveToFirst() && it.getInt(0) < 200) { "The link task queue is full." }
        }
        return database.insertOrThrow("tasks", null, ContentValues().apply {
            put("op_id", operation); put("target", target); put("deadline", deadline)
            put("actions", encrypt(actions.toString())); put("state", "queued")
        })
    }

    @Synchronized fun expire() {
        writableDatabase.execSQL("UPDATE tasks SET state='expired' WHERE deadline <= ? AND state IN ('queued','sending','awaiting_confirmation')",
            arrayOf(System.currentTimeMillis() / 1000))
    }

    @Synchronized fun tasks(target: String? = null, pendingOnly: Boolean = false): List<QueuedLinkTask> {
        expire()
        return readableDatabase.rawQuery(
            """SELECT number, op_id, target, deadline, actions, state FROM tasks
               WHERE (? IS NULL OR target = ?) AND (? = '0' OR state IN ('queued','sending'))
               ORDER BY number LIMIT 200""",
            arrayOf(target, target, if (pendingOnly) "1" else "0"),
        ).use { cursor ->
            buildList {
                while (cursor.moveToNext()) add(QueuedLinkTask(cursor.getLong(0), cursor.getString(1), cursor.getString(2),
                    cursor.getLong(3), JSONArray(decrypt(cursor.getBlob(4))), cursor.getString(5)))
            }
        }
    }

    @Synchronized fun sent(operation: String, approved: Boolean = false): Boolean = writableDatabase.update("tasks",
        ContentValues().apply { put("state", "sending") },
        "op_id=? AND deadline > ? AND (state IN ('queued','sending') OR (?='1' AND state='awaiting_confirmation'))",
        arrayOf(operation, (System.currentTimeMillis() / 1000).toString(), if (approved) "1" else "0")) == 1

    @Synchronized fun done(operation: String, result: JSONObject): Boolean = writableDatabase.update("tasks",
        ContentValues().apply {
            put("state", when {
                result.has("confirm_id") -> "awaiting_confirmation"
                result.optBoolean("ok") -> "done"
                else -> "failed"
            })
            val stored = if (result.has("confirm_id")) linkReply(false, "Waiting for fresh approval.") else result
            put("outcome", encrypt(stored.toString()))
        }, "op_id=? AND state='sending'", arrayOf(operation)) == 1

    @Synchronized fun cancel(number: Long): Boolean = writableDatabase.update("tasks",
        ContentValues().apply { put("state", "cancelled") }, "number=? AND state IN ('queued','awaiting_confirmation')", arrayOf(number.toString())) == 1

    @Synchronized fun revoke(peer: String) {
        writableDatabase.execSQL("UPDATE tasks SET state='cancelled' WHERE target=? AND state IN ('queued','sending','awaiting_confirmation')", arrayOf(peer))
    }

    @Synchronized fun receipt(peer: String, opId: String, hash: String): JSONObject? =
        readableDatabase.rawQuery("SELECT hash, response FROM receipts WHERE peer=? AND op_id=?", arrayOf(peer, opId)).use { cursor ->
            if (!cursor.moveToFirst()) null
            else if (cursor.getString(0) != hash) linkReply(false, "This operation ID already belongs to a different action.")
            else JSONObject(decrypt(cursor.getBlob(1)))
        }

    @Synchronized fun saveReceipt(peer: String, opId: String, hash: String, response: JSONObject) {
        val now = System.currentTimeMillis() / 1000
        val database = writableDatabase
        database.execSQL("DELETE FROM receipts WHERE expires <= ?", arrayOf(now))
        val encrypted = encrypt(response.toString())
        database.beginTransaction()
        try {
            database.execSQL("INSERT OR IGNORE INTO receipts VALUES (?,?,?,?,?)",
                arrayOf(peer, opId, hash, now + 608_400, encrypted))
            database.execSQL("UPDATE receipts SET response=? WHERE peer=? AND op_id=? AND hash=?",
                arrayOf(encrypted, peer, opId, hash))
            database.setTransactionSuccessful()
        } finally {
            database.endTransaction()
        }
    }

    @Synchronized fun audit(peer: String, action: String, outcome: String) {
        writableDatabase.execSQL("INSERT INTO audit VALUES (?,?,?,?)", arrayOf(System.currentTimeMillis() / 1000, peer, action, outcome))
    }
}
