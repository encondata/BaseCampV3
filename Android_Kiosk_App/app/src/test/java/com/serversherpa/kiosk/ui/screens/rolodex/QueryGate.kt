package com.serversherpa.kiosk.ui.screens.rolodex

import androidx.room.Room
import androidx.test.core.app.ApplicationProvider
import com.serversherpa.kiosk.data.db.KioskDatabase
import java.util.concurrent.Executor
import java.util.concurrent.Executors

/**
 * Room's query threads with a hold, so a test can see a screen while a read is still on its way:
 * while [hold] is on, every query of [database] waits; [release] lets them all run.
 */
internal class QueryGate : Executor {
    private val threads = Executors.newCachedThreadPool()
    private val held = mutableListOf<Runnable>()
    private var holding = false

    override fun execute(command: Runnable) {
        synchronized(this) {
            if (holding) {
                held += command
                return
            }
        }
        threads.execute(command)
    }

    fun hold() = synchronized(this) { holding = true }

    fun release() {
        val waiting = synchronized(this) {
            holding = false
            held.toList().also { held.clear() }
        }
        waiting.forEach(threads::execute)
    }

    /** An in-memory database (as [KioskDatabase.inMemory]) whose queries run through this gate. */
    fun database(): KioskDatabase =
        Room.inMemoryDatabaseBuilder(ApplicationProvider.getApplicationContext(), KioskDatabase::class.java)
            .setQueryExecutor(this).allowMainThreadQueries().build()
}
