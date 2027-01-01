package app.karayoke.tv

import org.json.JSONObject
import org.junit.Assert.*
import org.junit.Test

class SongQueueTest {
    private val queue = SongQueue()
    private var serial = 0
    private fun song(id: String) = Song("content://private/$id", id, "Test", "private-file", 100, "kyo", true,
        version = "secret-version", uri = "content://private/$id")

    private fun order(id: String) = JSONObject().put("requestId", "r${++serial}").put("action", "append")
        .put("songId", id).put("catalogRevision", "catalog")

    private fun removal(entry: QueueEntry) = JSONObject().put("requestId", "r${++serial}").put("action", "remove")
        .put("entryId", entry.entryId).put("expectedVersion", queue.version)

    private fun send(owner: String, body: JSONObject) =
        queue.command(owner, "Same guest name", body, "catalog", ::song)

    private fun add(id: String, owner: String = id.take(1)): JSONObject {
        val result = send(owner, order(id))
        assertEquals(200, result.status)
        return result.body
    }

    private fun drain(q: SongQueue) = buildList {
        while (q.current != null) {
            add(q.current!!.songId)
            assertEquals("loading", q.status)
            q.playing(q.launch)
            assertEquals("playing", q.status)
            q.finish(q.launch)
        }
        assertEquals("idle", q.status)
    }

    @Test fun firstRequestIsCurrentAndEachWaitingPersonGetsOneTurn() {
        val first = add("A1")
        assertTrue(first.isNull("position"))
        assertEquals(first.getString("entryId"), queue.current!!.entryId)
        assertEquals(1L, queue.version)
        val run = queue.launch
        assertEquals(1, add("A2").getInt("position"))
        assertEquals(2, add("A3").getInt("position"))
        assertEquals(1, add("B1").getInt("position"))
        assertEquals(3, add("B2").getInt("position"))
        assertNull(queue.appendTv("T1", song("T1")))
        assertNull(queue.appendTv("T2", song("T2")))
        val expected = listOf("A1", "B1", "T1", "A2", "B2", "T2", "A3")
        assertEquals(expected.drop(1), queue.waiting.map { it.songId })
        assertEquals(run, queue.launch)
        assertEquals(expected, drain(queue))
        add("C1")
        assertEquals(listOf("C1"), drain(queue))
    }

    @Test fun removingLastTurnAndRejoiningGoesToTheBack() {
        add("A1")
        add("A2")
        add("B1")
        add("C1")
        val first = removal(queue.waiting.first())
        val stale = removal(queue.waiting[1])
        assertEquals(403, send("C", first).status)
        assertEquals(200, send("B", first).status)
        assertEquals(200, send("B", first).status)
        assertEquals(409, send("C", stale).status)
        assertEquals(409, send("A", removal(queue.current!!)).status)
        add("B2")
        assertEquals(listOf("A1", "C1", "B2", "A2"), drain(queue))
    }

    @Test fun removingFirstTurnWhenOthersRemainPreservesTheTurn() {
        listOf("A1", "B1", "C1", "B2").forEach { add(it) }
        assertTrue(queue.remove(queue.waiting.first().entryId))
        assertEquals(listOf("A1", "B2", "C1"), drain(queue))
    }

    @Test fun repeatsStayIdempotentAfterTheLastSongAndAfterCatalogueChanges() {
        val original = order("A1")
        val result = send("A", original)
        (2..10).forEach { add("A$it") }
        assertEquals((1..10).map { "A$it" }, drain(queue))
        val before = queue.version
        val retry = queue.command("A", "Same guest name", JSONObject(original.toString()), "new") { null }
        assertEquals(200, retry.status)
        assertEquals(result.body.getString("entryId"), retry.body.getString("entryId"))
        assertEquals(result.body.getLong("queueVersion"), retry.body.getLong("queueVersion"))
        assertEquals(before, queue.version)
        assertEquals("idle", queue.status)
        assertEquals(409, send("A", original.put("songId", "A2")).status)
        assertEquals(200, send("B", original).status)
        add("A2")
        assertEquals(listOf("A2", "A2"), drain(queue))
    }

    @Test fun laterCommandsCannotResumePausedFailedOrInterruptedRunsAndEndFiresOnce() {
        add("A1")
        val run = queue.launch
        queue.playing(run, paused = true)
        add("B1")
        assertEquals("paused", queue.status)
        queue.interrupt(run)
        queue.finish(run)
        queue.playing(run)
        add("A2")
        assertEquals("interrupted", queue.status)
        queue.retry()
        val retry = queue.launch
        assertNotEquals(run, retry)
        assertEquals("A1", queue.current!!.songId)
        queue.finish(retry)
        queue.finish(retry)
        queue.interrupt(retry)
        assertEquals("B1", queue.current!!.songId)
        queue.interrupt(queue.launch)
        queue.finish(queue.launch)
        assertEquals(listOf("A2"), drain(queue))
    }

    @Test fun localKyoFinishesOfflineAndOnlyValidPendingRequestsWaitForThePc() {
        add("A1")
        add("A2")
        val run = queue.launch
        queue.playing(run)
        val before = queue.version
        queue.sourceAvailable(false)
        queue.sourceAvailable(false)
        assertEquals(before + 1, queue.version)
        assertEquals(run, queue.launch)
        assertEquals("playing", queue.status)
        val next = add("B1")
        assertTrue(next.getBoolean("waitingForSource"))
        assertEquals(1, next.getInt("position"))
        add("C1")
        val view = queue.snapshot("B", "catalog") {
            if (it == "C1") song(it).copy(version = "replacement") else song(it)
        }
        assertFalse(view.getBoolean("sourceOnline"))
        assertFalse(view.getJSONObject("current").getBoolean("waitingForSource"))
        val waiting = view.getJSONArray("waiting")
        assertTrue(waiting.getJSONObject(0).getBoolean("available"))
        assertTrue(waiting.getJSONObject(0).getBoolean("waitingForSource"))
        assertFalse(waiting.getJSONObject(1).getBoolean("available"))
        assertFalse(waiting.getJSONObject(1).getBoolean("waitingForSource"))
        assertTrue(waiting.getJSONObject(2).getBoolean("waitingForSource"))
        queue.finish(run)
        assertEquals("waiting_source", queue.status)
        assertEquals(next.getString("entryId"), queue.current!!.entryId)
        assertTrue(queue.snapshot("B", "catalog", ::song).getJSONObject("current").getBoolean("waitingForSource"))
        queue.sourceAvailable(true)
        assertFalse(queue.snapshot("B", "catalog", ::song).getJSONObject("current").getBoolean("waitingForSource"))
        assertEquals(listOf("B1", "C1", "A2"), drain(queue))
    }

    @Test fun firstOfflineOrderReservesOneTurnAndCanBeSkippedBeforeReconnect() {
        queue.sourceAvailable(false)
        val order = order("A1")
        val receipt = send("A", order).body
        assertTrue(receipt.getBoolean("waitingForSource"))
        assertTrue(receipt.isNull("position"))
        assertEquals("waiting_source", queue.status)
        val held = queue.launch
        queue.playing(held)
        assertEquals("waiting_source", queue.status)
        add("A2")
        queue.appendTv("T1", song("T1"))
        queue.finish(held)
        assertEquals("T1", queue.current!!.songId)
        assertEquals("waiting_source", queue.status)
        val skipped = queue.launch
        queue.sourceAvailable(true)
        val resumed = queue.launch
        assertNotEquals(skipped, resumed)
        val version = queue.version
        queue.sourceAvailable(true)
        queue.finish(skipped)
        queue.waitForSource(held)
        assertEquals(receipt.toString(), send("A", order).body.toString())
        assertEquals(version, queue.version)
        assertEquals(resumed, queue.launch)
        assertEquals(listOf("T1", "A2"), drain(queue))
    }

    @Test fun failedPreparationHoldsTheSameTurnAndStaleCallbacksCannotPauseTheRetry() {
        add("A1")
        add("B1")
        val first = queue.current
        val preparing = queue.launch
        queue.sourceAvailable(false)
        assertEquals("loading", queue.status)
        assertEquals(preparing, queue.launch)
        queue.waitForSource(preparing)
        assertEquals("waiting_source", queue.status)
        assertNotEquals(preparing, queue.launch)
        val version = queue.version
        queue.finish(preparing)
        queue.interrupt(preparing)
        queue.waitForSource(preparing)
        assertEquals(version, queue.version)
        queue.sourceAvailable(true)
        queue.waitForSource(preparing)
        assertTrue(queue.sourceOnline)
        assertEquals(first, queue.current)
        assertEquals("loading", queue.status)
        queue.waitForSource(queue.launch)
        assertFalse(queue.sourceOnline)
        assertEquals("waiting_source", queue.status)
        queue.sourceAvailable(true)
        assertEquals(listOf("A1", "B1"), drain(queue))
    }

    @Test fun reconnectNeverOverridesPauseManualStopOneOffOrRestore() {
        add("A1")
        val run = queue.launch
        queue.playing(run, paused = true)
        queue.sourceAvailable(false)
        add("B1")
        queue.sourceAvailable(true)
        queue.waitForSource(run)
        assertTrue(queue.sourceOnline)
        assertEquals("paused", queue.status)
        assertEquals(run, queue.launch)
        queue.interrupt(run)
        queue.sourceAvailable(false)
        queue.sourceAvailable(true)
        assertEquals("interrupted", queue.status)
        queue.sourceAvailable(false)
        queue.retry()
        assertEquals("waiting_source", queue.status)
        val restored = SongQueue()
        restored.sourceAvailable(false)
        assertTrue(restored.restore(queue.save()))
        restored.sourceAvailable(true)
        assertEquals("interrupted", restored.status)
        restored.retry()
        assertEquals(listOf("A1", "B1"), drain(restored))

        queue.clear()
        queue.busy(true)
        add("C1")
        queue.sourceAvailable(true)
        assertEquals("busy", queue.status)
        queue.busy(false)
        assertEquals("interrupted", queue.status)
        queue.retry()
        assertEquals(listOf("C1"), drain(queue))
    }

    @Test fun limitCountsWaitingOnlyAndFullQueueAllowsRetryOrSkip() {
        add("current", "A")
        queue.interrupt(queue.launch)
        repeat(10) { add("A$it") }
        assertEquals("participant_limit", send("A", order("extra")).body.getString("error"))
        repeat(9) { owner -> repeat(10) { add("X$it", "X$owner") } }
        assertEquals(100, queue.waiting.size)
        assertEquals("queue_full", queue.appendTv("T1", song("T1")))
        queue.retry()
        assertEquals("current", queue.current!!.songId)
        queue.finish(queue.launch)
        assertEquals("X0", queue.current!!.owner)
        assertEquals(99, queue.waiting.size)
        queue.clearWaiting()
        assertEquals(listOf("X0"), drain(queue))
    }

    @Test fun oneOffFileHasNoMetadataAndItsEndWaitsForTv() {
        queue.busy(true)
        add("A1")
        add("A2")
        add("B1")
        val state = queue.snapshot("A", "catalog", ::song)
        assertEquals("busy", state.getString("status"))
        assertTrue(state.isNull("current"))
        queue.busy(false)
        assertEquals("interrupted", queue.status)
        assertNull(queue.current)
        val saved = queue.save()
        queue.clear()
        assertTrue(queue.restore(saved))
        assertEquals("interrupted", queue.status)
        queue.retry()
        assertEquals(listOf("A1", "B1", "A2"), drain(queue))
    }

    @Test fun restoringAnonymouslyPreservesDistinctAuthorsEvenWithTheSameName() {
        listOf("A1", "A2", "B1", "B2", "C1", "C2").forEach { add(it) }
        queue.forgetGuest("A")
        assertNotEquals(queue.current!!.name, queue.waiting.first().name)
        val saved = queue.save()
        assertFalse(saved.contains("Same guest name"))
        assertFalse(saved.contains("private"))
        queue.closeGuests()
        val next = SongQueue()
        assertTrue(next.restore(saved))
        assertEquals("interrupted", next.status)
        assertEquals("A1", next.current!!.songId)
        assertNotEquals(next.current!!.name, next.waiting.first().name)
        next.appendTv("TV1", song("TV1"))
        assertEquals("interrupted", next.status)
        next.retry()
        assertEquals(listOf("A1", "B1", "C1", "TV1", "A2", "B2", "C2"), drain(next))
        assertEquals(listOf("A1", "B1", "C1", "A2", "B2", "C2"), drain(queue))
    }

    @Test fun projectionMatchesActualPlaybackAndSurvivesRestoreAtEachTurn() {
        listOf("A1", "A2", "A3", "B1", "C1", "C2", "D1", "B2", "B3", "E1").forEach { add(it) }
        while (queue.current != null) {
            val expected = queue.waiting.map { it.entryId }
            val restored = SongQueue()
            assertTrue(restored.restore(queue.save()))
            assertEquals(expected, restored.waiting.map { it.entryId })
            queue.finish(queue.launch)
            assertEquals(expected.firstOrNull(), queue.current?.entryId)
            assertEquals(expected.drop(1), queue.waiting.map { it.entryId })
        }
    }

    @Test fun staleOrInjectedCommandsNeverChangeStateAndBadRestoresAreAtomic() {
        assertEquals(400, send("A", order("S").put("url", "file:///test")).status)
        assertEquals(400, send("A", order("S").put("action", "skip")).status)
        assertEquals(400, send("A", order("S").put("songId", "../x")).status)
        assertEquals(409, send("A", order("S").put("catalogRevision", "old")).status)
        assertEquals(404, queue.command("A", "Guest", order("S"), "catalog") { null }.status)
        assertEquals(409, queue.command("A", "Guest", order("S"), "catalog") { song(it).copy(available = false) }.status)
        assertFalse(queue.restore("broken"))
        assertFalse(queue.restore(queue.save()))
        assertNull(queue.current)
        assertEquals(0L, queue.version)
        add("A1")
        add("B1")
        val data = JSONObject(queue.save())
        data.getJSONArray("waiting").put(data.getJSONObject("current"))
        val fresh = SongQueue()
        assertFalse(fresh.restore(data.toString()))
        assertNull(fresh.current)
        assertTrue(fresh.waiting.isEmpty())
    }

    @Test fun corruptedPcDataCannotBecomeAPlayableOrReorderedQueue() {
        listOf("A1", "B1", "B2", "C1").forEach { add(it) }
        val saved = queue.save()
        val next = SongQueue()
        assertFalse(next.restore(saved + "{}"))
        for ((key, value) in listOf("durationMs" to "100", "available" to false, "hasVocals" to "true",
            "version" to "file:///test", "owner" to "", "songId" to "../s", "title" to "a\nb")) {
            val copy = JSONObject(saved)
            copy.getJSONObject("current").put(key, value)
            assertFalse(key, next.restore(copy.toString()))
        }
        val reordered = JSONObject(saved)
        val rows = reordered.getJSONArray("waiting")
        val c1 = rows.getJSONObject(1)
        rows.put(1, rows.getJSONObject(2)).put(2, c1)
        assertFalse(next.restore(reordered.toString()))
        assertEquals(0L, next.version)
        assertTrue(next.restore(saved))
        assertFalse(next.restore(saved))
        next.retry()
        assertEquals(listOf("A1", "B1", "C1", "B2"), drain(next))
    }

    @Test fun requestBudgetKeepsFirstReceiptAndFailuresAndIsIsolatedByParticipant() {
        val first = order("A1")
        val accepted = send("A", first).body.getString("entryId")
        val missing = order("A2")
        assertEquals(404, queue.command("A", "A", missing, "catalog") { null }.status)
        assertEquals(404, send("A", missing).status)
        repeat(510) { send("A", order("A3").put("catalogRevision", "old")) }
        assertEquals("command_limit", send("A", order("A4")).body.getString("error"))
        assertEquals(accepted, send("A", first).body.getString("entryId"))
        add("B1")
        assertEquals(listOf("A1", "B1"), drain(queue))
    }

    @Test fun guestViewsExcludePrivateDataAndDoNotSubstituteChangedOrDeletedSongs() {
        add("A1")
        add("B1")
        add("C1")
        val view = queue.snapshot("A", "catalog") {
            when (it) {
                "B1" -> song("Replacement").copy(version = "new")
                "C1" -> null
                else -> song(it)
            }
        }
        val current = view.getJSONObject("current")
        assertTrue(current.getBoolean("mine"))
        assertTrue(current.getBoolean("available"))
        val waiting = view.getJSONArray("waiting")
        assertEquals("B1", waiting.getJSONObject(0).getString("title"))
        assertFalse(waiting.getJSONObject(0).getBoolean("mine"))
        assertFalse(waiting.getJSONObject(0).getBoolean("available"))
        assertFalse(waiting.getJSONObject(1).getBoolean("available"))
        for (text in listOf("secret", "private", "owner", "content:", "participantId", "Replacement")) {
            assertFalse(text, view.toString().contains(text))
        }
    }
}
