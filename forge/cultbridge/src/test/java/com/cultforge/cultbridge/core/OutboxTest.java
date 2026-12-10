package com.cultforge.cultbridge.core;

import org.junit.jupiter.api.Test;
import org.junit.jupiter.api.io.TempDir;

import java.io.IOException;
import java.nio.charset.StandardCharsets;
import java.nio.file.Files;
import java.nio.file.Path;
import java.nio.file.StandardOpenOption;
import java.util.List;
import java.util.stream.Stream;

import static org.junit.jupiter.api.Assertions.assertEquals;
import static org.junit.jupiter.api.Assertions.assertNotEquals;
import static org.junit.jupiter.api.Assertions.assertNull;
import static org.junit.jupiter.api.Assertions.assertTrue;

class OutboxTest {
    private static EventRecord pickup(int n) {
        return new EventRecord("item_collected", 1_000L + n, "00000000-0000-0000-0000-000000000001", "Steve",
                "survival", 0, "minecraft:overworld",
                EventRecord.data("item", "minecraft:cobblestone", "count", n, "source", "world"));
    }

    private static void appendN(Outbox o, int from, int count) throws IOException {
        for (int i = 0; i < count; i++) {
            int n = from + i;
            o.append(seq -> FrameCodec.eventLine(seq, pickup(n)));
        }
        o.flush();
    }

    private static long segmentFiles(Path root) throws IOException {
        try (Stream<Path> s = Files.list(root.resolve("outbox"))) {
            return s.filter(p -> p.getFileName().toString().startsWith("segment-")).count();
        }
    }

    @Test
    void appendAssignsContiguousSeqsAndReplays(@TempDir Path dir) throws IOException {
        try (Outbox o = Outbox.open(dir)) {
            appendN(o, 1, 10);
            assertEquals(11, o.nextSeq());
            List<String> lines = o.read(1, 500, 1 << 20);
            assertEquals(10, lines.size());
            for (int i = 0; i < 10; i++) {
                assertEquals(i + 1, FrameCodec.seqOf(lines.get(i)));
            }
            assertEquals(4, FrameCodec.seqOf(o.read(4, 1, 1 << 20).get(0)));
        }
    }

    @Test
    void survivesRestartAndReplaysFromDisk(@TempDir Path dir) throws IOException {
        String stream;
        try (Outbox o = Outbox.open(dir)) {
            appendN(o, 1, 25);
            o.ack(10);
            stream = o.streamId();
        }
        try (Outbox o = Outbox.open(dir)) {
            assertEquals(stream, o.streamId(), "stream id must persist");
            assertEquals(26, o.nextSeq());
            assertEquals(10, o.ackedSeq());
            List<String> replay = o.read(11, 500, 1 << 20);
            assertEquals(15, replay.size());
            assertEquals(11, FrameCodec.seqOf(replay.get(0)));
            appendN(o, 100, 1);
            assertEquals(27, o.nextSeq());
        }
    }

    @Test
    void ackDeletesFullyAckedSegments(@TempDir Path dir) throws IOException {
        try (Outbox o = Outbox.open(dir, 2_000, 1 << 20)) {
            appendN(o, 1, 60);
            assertTrue(o.segmentCount() > 2, "small segments should rotate");
            long before = segmentFiles(dir);
            o.ack(40);
            assertTrue(segmentFiles(dir) < before, "acked segments must be deleted");
            assertEquals(41, FrameCodec.seqOf(o.read(41, 1, 1 << 20).get(0)));
            o.ack(60);
            assertEquals(0, segmentFiles(dir));
            assertEquals(0, o.totalBytes());
            appendN(o, 61, 2);
            assertEquals(61, FrameCodec.seqOf(o.read(61, 5, 1 << 20).get(0)));
        }
    }

    @Test
    void capRefusesNewEventsButAcceptsGapMarker(@TempDir Path dir) throws IOException {
        try (Outbox o = Outbox.open(dir, 1_000, 3_000)) {
            int written = 0;
            for (int i = 0; i < 100; i++) {
                int n = i;
                if (o.append(seq -> FrameCodec.eventLine(seq, pickup(n))) < 0) {
                    break;
                }
                written++;
            }
            assertTrue(written > 0 && written < 100, "cap must stop appends");
            long next = o.nextSeq();
            assertEquals(-1, o.append(seq -> FrameCodec.eventLine(seq, pickup(1))));
            assertEquals(next, o.nextSeq(), "refused append must not consume a seq");
            long gap = o.appendGap("outbox_cap");
            assertEquals(next, gap);
            o.flush();
            List<String> lines = o.read(gap, 1, 1 << 20);
            assertEquals("outbox_cap", FrameCodec.gapReason(lines.get(0)));
            // Oldest unacked data is kept.
            assertEquals(1, FrameCodec.seqOf(o.read(1, 1, 1 << 20).get(0)));
        }
    }

    @Test
    void tornTrailingLineIsDropped(@TempDir Path dir) throws IOException {
        try (Outbox o = Outbox.open(dir)) {
            appendN(o, 1, 3);
        }
        Path seg = dir.resolve("outbox").resolve("segment-0.jsonl");
        Files.writeString(seg, "{\"seq\":4,\"ts\":1,\"ty", StandardCharsets.UTF_8, StandardOpenOption.APPEND);
        try (Outbox o = Outbox.open(dir)) {
            assertEquals(4, o.nextSeq(), "torn line must not count");
            assertEquals(3, o.read(1, 10, 1 << 20).size());
        }
    }

    @Test
    void readRespectsByteBudget(@TempDir Path dir) throws IOException {
        try (Outbox o = Outbox.open(dir)) {
            appendN(o, 1, 50);
            int lineLen = o.read(1, 1, 1 << 20).get(0).length();
            List<String> part = o.read(1, 500, lineLen * 5L + 10);
            assertEquals(5, part.size());
        }
    }

    @Test
    void corruptStateStartsNewStream(@TempDir Path dir) throws IOException {
        String first;
        try (Outbox o = Outbox.open(dir)) {
            appendN(o, 1, 2);
            first = o.streamId();
        }
        Files.writeString(dir.resolve("state.json"), "not json", StandardCharsets.UTF_8);
        try (Outbox o = Outbox.open(dir)) {
            assertNotEquals(first, o.streamId());
            assertEquals(1, o.nextSeq());
            assertNull(FrameCodec.gapReason(FrameCodec.eventLine(1, pickup(1))));
        }
    }
}
