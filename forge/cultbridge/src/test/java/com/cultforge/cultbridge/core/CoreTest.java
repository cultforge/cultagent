package com.cultforge.cultbridge.core;

import com.google.gson.JsonArray;
import com.google.gson.JsonObject;
import org.junit.jupiter.api.Test;
import org.junit.jupiter.api.io.TempDir;

import java.io.IOException;
import java.nio.charset.StandardCharsets;
import java.nio.file.Files;
import java.nio.file.Path;
import java.util.List;
import java.util.Map;
import java.util.Random;
import java.util.Set;

import static org.junit.jupiter.api.Assertions.assertEquals;
import static org.junit.jupiter.api.Assertions.assertFalse;
import static org.junit.jupiter.api.Assertions.assertNull;
import static org.junit.jupiter.api.Assertions.assertThrows;
import static org.junit.jupiter.api.Assertions.assertTrue;

class CoreTest {
    private static final String A = "00000000-0000-0000-0000-00000000000a";
    private static final String B = "00000000-0000-0000-0000-00000000000b";

    private static EventRecord pickup(String uuid, String item, int count, String source) {
        return new EventRecord("item_collected", 1L, uuid, "P", "survival", 0, "minecraft:overworld",
                EventRecord.data("item", item, "count", count, "source", source));
    }

    private static EventRecord leave(String uuid) {
        return new EventRecord("player_leave", 2L, uuid, "P", "survival", 0, "minecraft:overworld",
                EventRecord.data("session_s", 5));
    }

    // --- Aggregator -------------------------------------------------------------------------

    @Test
    void aggregatorCoalescesPerPlayerItemSource() {
        Aggregator agg = new Aggregator(500);
        assertTrue(agg.offer(pickup(A, "minecraft:cobblestone", 12, "world"), 0).isEmpty());
        assertTrue(agg.offer(pickup(A, "minecraft:cobblestone", 8, "world"), 100).isEmpty());
        assertTrue(agg.offer(pickup(A, "minecraft:cobblestone", 3, "player_drop"), 100).isEmpty());
        assertTrue(agg.offer(pickup(B, "minecraft:cobblestone", 1, "world"), 200).isEmpty());
        assertTrue(agg.flushDue(400).isEmpty());
        List<EventRecord> out = agg.flushDue(600);
        assertEquals(2, out.size(), "B opened at 200 is not due yet");
        assertEquals(20, out.get(0).count());
        assertEquals("world", out.get(0).data.get("source"));
        assertEquals(3, out.get(1).count());
        assertEquals("player_drop", out.get(1).data.get("source"));
        assertEquals(1, agg.flushDue(700).size());
        assertEquals(0, agg.pendingCount());
    }

    @Test
    void aggregatorKeepsPerPlayerOrder() {
        Aggregator agg = new Aggregator(500);
        agg.offer(pickup(A, "minecraft:dirt", 4, "world"), 0);
        agg.offer(pickup(B, "minecraft:dirt", 1, "world"), 0);
        List<EventRecord> out = agg.offer(leave(A), 10);
        assertEquals(2, out.size(), "A's pending pickup must be flushed before A's leave");
        assertEquals("item_collected", out.get(0).type);
        assertEquals("player_leave", out.get(1).type);
        assertEquals(1, agg.pendingCount(), "B's pickup stays pending");
        assertEquals(1, agg.flushAll().size());
    }

    @Test
    void aggregatorWindowZeroPassesThrough() {
        Aggregator agg = new Aggregator(0);
        agg.setWindowMs(0);
        assertEquals(1, agg.offer(pickup(A, "minecraft:dirt", 1, "world"), 0).size());
    }

    // --- FrameCodec -------------------------------------------------------------------------

    @Test
    void eventLineMatchesProtocol() {
        String line = FrameCodec.eventLine(1040, pickup(A, "minecraft:cobblestone", 12, "world"));
        JsonObject o = FrameCodec.parse(line);
        assertEquals(1040, o.get("seq").getAsLong());
        assertEquals("item_collected", o.get("type").getAsString());
        JsonObject player = o.getAsJsonObject("player");
        assertEquals(A, player.get("uuid").getAsString());
        assertEquals("survival", player.get("gm").getAsString());
        assertEquals(0, player.get("op").getAsInt());
        assertEquals(12, o.getAsJsonObject("data").get("count").getAsInt());
        assertEquals(Set.of("seq", "ts", "type", "player", "dim", "data"), o.keySet());
        assertTrue(line.startsWith("{\"seq\":1040,"));
        assertNull(FrameCodec.gapReason(line));
    }

    @Test
    void eventsFrameIsContiguousAndParsable() {
        List<String> lines = List.of(
                FrameCodec.eventLine(7, pickup(A, "minecraft:dirt", 1, "world")),
                FrameCodec.eventLine(8, leave(A)));
        JsonObject frame = FrameCodec.parse(FrameCodec.eventsFrame(lines));
        assertEquals("events", frame.get("t").getAsString());
        assertEquals(7, frame.get("from").getAsLong());
        assertEquals(8, frame.get("to").getAsLong());
        JsonArray items = frame.getAsJsonArray("items");
        assertEquals(2, items.size());
        assertEquals(8, items.get(1).getAsJsonObject().get("seq").getAsLong());
    }

    @Test
    void gapAndResultFrames() {
        String gap = FrameCodec.gapLine(55, "queue_full");
        assertEquals(55, FrameCodec.seqOf(gap));
        assertEquals("queue_full", FrameCodec.gapReason(gap));
        JsonObject gf = FrameCodec.parse(FrameCodec.gapFrame(55, 60, "queue_full"));
        assertEquals("gap", gf.get("t").getAsString());
        JsonObject r = FrameCodec.parse(FrameCodec.actionResult("ex_1:0", "deferred", true, "player_offline", false,
                Map.of()));
        assertEquals("action_result", r.get("t").getAsString());
        assertEquals("player_offline", r.get("code").getAsString());
        assertFalse(r.get("durable").getAsBoolean());
        JsonObject d = FrameCodec.parse(FrameCodec.durableFrame(List.of("ex_1:0", "ex_1:1")));
        assertEquals(2, d.getAsJsonArray("keys").size());
        assertThrows(IllegalArgumentException.class, () -> FrameCodec.parse("[1,2]"));
    }

    @Test
    void textIsNotHtmlEscaped() {
        String line = FrameCodec.eventLine(1, new EventRecord("player_command", 1L, A, "P", null, -1, null,
                EventRecord.data("args", List.of("<info>", "a=b"))));
        assertTrue(line.contains("<info>"));
        assertFalse(line.contains("\"gm\""));
        assertFalse(line.contains("\"op\""));
    }

    // --- CommandGate ------------------------------------------------------------------------

    @Test
    void commandGateAllowlistAndClamp() {
        CommandGate gate = CommandGate.defaults();
        assertNull(gate.check("give 00000000-0000-0000-0000-00000000000a minecraft:diamond 1"));
        assertNull(gate.check("/effect give @a minecraft:speed 10"));
        assertEquals("command_denied", gate.check("op Steve"));
        assertEquals("command_denied", gate.check("stop"));
        assertEquals("command_denied", gate.check("minecraft:give @p dirt"));
        assertEquals("command_denied", gate.check("execute run op Steve"));
        assertEquals("bad_params", gate.check(""));
        assertEquals("bad_params", gate.check("give @p dirt\nop Steve"));
        assertEquals("bad_params", gate.check("give " + "x".repeat(300)));
        assertEquals(2, new CommandGate(List.of("op"), 4).permissionLevel());
        assertEquals(0, new CommandGate(List.of("op"), -3).permissionLevel());
        assertEquals("give", CommandGate.rootOf("  /GIVE @p dirt"));
        assertEquals("give @p dirt", CommandGate.bare("/give @p dirt"));
    }

    // --- Backoff ----------------------------------------------------------------------------

    @Test
    void backoffDoublesToCapWithJitter() {
        Backoff b = new Backoff(500, 30_000, new Random(42));
        long[] ceilings = new long[10];
        for (int i = 0; i < 10; i++) {
            ceilings[i] = b.ceilingMs();
            long d = b.nextDelayMs();
            assertTrue(d >= 0 && d <= ceilings[i], "delay within [0, ceiling]");
        }
        assertEquals(500, ceilings[0]);
        assertEquals(1000, ceilings[1]);
        assertEquals(16_000, ceilings[5]);
        assertEquals(30_000, ceilings[6]);
        assertEquals(30_000, ceilings[9]);
        b.reset();
        assertEquals(500, b.ceilingMs());
    }

    // --- EventQueue / Endpoint --------------------------------------------------------------

    @Test
    void queueDropsWhenFullAndGatesSubscriptions() {
        EventQueue q = new EventQueue(2);
        q.offer(leave(A));
        q.offer(leave(A));
        q.offer(leave(A));
        assertEquals(1, q.takeDropped());
        assertEquals(0, q.takeDropped());
        assertTrue(q.wants("item_collected"));
        q.setSubscriptions(Set.of("block_broken"));
        assertFalse(q.wants("item_collected"));
        assertTrue(q.wants("player_join"), "join is always on");
        assertTrue(q.wants("block_broken"));
    }

    @Test
    void endpointFileIsValidated(@TempDir Path dir) throws IOException {
        Path f = dir.resolve("ep.json");
        Files.writeString(f, "{\"proto\":1,\"host\":\"127.0.0.1\",\"port\":5000,\"token\":\"cbt_secret\","
                + "\"server_id\":\"srv_a\",\"issued_at\":1}", StandardCharsets.UTF_8);
        Endpoint ep = Endpoint.read(f, "srv_a");
        assertEquals("ws://127.0.0.1:5000/bridge/v1", ep.uri());
        assertFalse(ep.toString().contains("cbt_secret"), "token must never be printed");
        assertThrows(IOException.class, () -> Endpoint.read(f, "srv_b"));
        Files.writeString(f, "{\"host\":\"10.0.0.5\",\"port\":5000,\"token\":\"t\",\"server_id\":\"srv_a\"}",
                StandardCharsets.UTF_8);
        assertThrows(IOException.class, () -> Endpoint.read(f, "srv_a"));
    }
}
