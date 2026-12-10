package com.cultforge.cultbridge.core;

import com.google.gson.JsonObject;
import com.google.gson.JsonParser;

import java.io.BufferedReader;
import java.io.BufferedWriter;
import java.io.IOException;
import java.nio.charset.StandardCharsets;
import java.nio.file.AtomicMoveNotSupportedException;
import java.nio.file.DirectoryStream;
import java.nio.file.Files;
import java.nio.file.Path;
import java.nio.file.StandardCopyOption;
import java.nio.file.StandardOpenOption;
import java.util.ArrayDeque;
import java.util.ArrayList;
import java.util.Iterator;
import java.util.List;
import java.util.UUID;
import java.util.function.LongFunction;
import java.util.regex.Matcher;
import java.util.regex.Pattern;

/**
 * Append-only on-disk outbox: {@code <dir>/outbox/segment-<n>.jsonl} + {@code <dir>/state.json}.
 * Every line is one protocol event item (or gap marker) with a contiguous seq. Segments are
 * deleted once fully acknowledged. Survives CultAgent restarts and JVM crashes (lines are
 * flushed to the OS after each batch). Bridge thread only; not thread-safe.
 */
public final class Outbox implements AutoCloseable {
    public static final long DEFAULT_SEGMENT_BYTES = 4L * 1024 * 1024;
    public static final long DEFAULT_CAP_BYTES = 64L * 1024 * 1024;
    private static final int TAIL_CACHE_LINES = 50_000;
    private static final Pattern SEGMENT = Pattern.compile("segment-(\\d+)\\.jsonl");

    private static final class Segment {
        final int n;
        final Path path;
        long first = -1;
        long last = -1;
        long bytes;

        Segment(int n, Path path) {
            this.n = n;
            this.path = path;
        }
    }

    private final Path root;
    private final Path outboxDir;
    private final Path stateFile;
    private final long segmentBytes;
    private final long capBytes;
    private final List<Segment> segments = new ArrayList<>();
    private final ArrayDeque<String> tail = new ArrayDeque<>();
    private long tailFirstSeq = -1;
    private BufferedWriter writer;
    private String streamId;
    private long nextSeq = 1;
    private long ackedSeq;
    private long totalBytes;
    private boolean dirty;

    private Outbox(Path root, long segmentBytes, long capBytes) {
        this.root = root;
        this.outboxDir = root.resolve("outbox");
        this.stateFile = root.resolve("state.json");
        this.segmentBytes = segmentBytes;
        this.capBytes = capBytes;
    }

    public static Outbox open(Path root) throws IOException {
        return open(root, DEFAULT_SEGMENT_BYTES, DEFAULT_CAP_BYTES);
    }

    public static Outbox open(Path root, long segmentBytes, long capBytes) throws IOException {
        Outbox o = new Outbox(root, segmentBytes, capBytes);
        o.load();
        return o;
    }

    private void load() throws IOException {
        Files.createDirectories(outboxDir);
        if (Files.isRegularFile(stateFile)) {
            try {
                JsonObject st = JsonParser.parseString(Files.readString(stateFile, StandardCharsets.UTF_8))
                        .getAsJsonObject();
                streamId = FrameCodec.str(st, "stream_id", null);
                nextSeq = Math.max(1, FrameCodec.num(st, "next_seq", 1));
                ackedSeq = Math.max(0, FrameCodec.num(st, "acked_seq", 0));
            } catch (RuntimeException ex) {
                streamId = null;
            }
        }
        if (streamId == null || !isUuid(streamId)) {
            // A new stream: seqs restart; CultAgent keys its cursor by stream_id.
            streamId = UUID.randomUUID().toString();
            nextSeq = 1;
            ackedSeq = 0;
            deleteAllSegments();
        }
        List<Segment> found = new ArrayList<>();
        try (DirectoryStream<Path> ds = Files.newDirectoryStream(outboxDir, "segment-*.jsonl")) {
            for (Path p : ds) {
                Matcher m = SEGMENT.matcher(p.getFileName().toString());
                if (m.matches()) {
                    found.add(new Segment(Integer.parseInt(m.group(1)), p));
                }
            }
        }
        found.sort((a, b) -> Integer.compare(a.n, b.n));
        for (Segment s : found) {
            scanSegment(s);
            if (s.first < 0 || s.last <= ackedSeq) {
                Files.deleteIfExists(s.path);
                continue;
            }
            segments.add(s);
            totalBytes += s.bytes;
            nextSeq = Math.max(nextSeq, s.last + 1);
        }
        saveState();
    }

    /** Reads a segment, dropping a torn trailing line left by a crash mid-write. */
    private void scanSegment(Segment s) throws IOException {
        List<String> lines = Files.readAllLines(s.path, StandardCharsets.UTF_8);
        List<String> good = new ArrayList<>(lines.size());
        boolean torn = false;
        for (String line : lines) {
            if (line.isEmpty()) {
                continue;
            }
            try {
                JsonParser.parseString(line).getAsJsonObject();
                FrameCodec.seqOf(line);
                good.add(line);
            } catch (RuntimeException ex) {
                torn = true;
            }
        }
        if (torn) {
            Files.write(s.path, good, StandardCharsets.UTF_8);
        }
        long bytes = 0;
        for (String line : good) {
            bytes += line.getBytes(StandardCharsets.UTF_8).length + 1;
        }
        s.bytes = bytes;
        if (!good.isEmpty()) {
            s.first = FrameCodec.seqOf(good.get(0));
            s.last = FrameCodec.seqOf(good.get(good.size() - 1));
        }
    }

    private void deleteAllSegments() throws IOException {
        if (!Files.isDirectory(outboxDir)) {
            return;
        }
        try (DirectoryStream<Path> ds = Files.newDirectoryStream(outboxDir, "segment-*.jsonl")) {
            for (Path p : ds) {
                Files.deleteIfExists(p);
            }
        }
    }

    private static boolean isUuid(String s) {
        try {
            return UUID.fromString(s).toString().equals(s);
        } catch (IllegalArgumentException ex) {
            return false;
        }
    }

    public String streamId() {
        return streamId;
    }

    public long nextSeq() {
        return nextSeq;
    }

    public long ackedSeq() {
        return ackedSeq;
    }

    public long totalBytes() {
        return totalBytes;
    }

    public int segmentCount() {
        return segments.size();
    }

    /** First seq still available for (re)sending, or nextSeq when empty. */
    public long firstAvailableSeq() {
        for (Segment s : segments) {
            if (s.last > ackedSeq) {
                return Math.max(s.first, ackedSeq + 1);
            }
        }
        return nextSeq;
    }

    /**
     * Append an event line. The encoder receives the assigned seq. Returns the seq, or -1 when the
     * cap is reached (the caller must account the drop and later append a gap marker).
     */
    public long append(LongFunction<String> encoder) throws IOException {
        long seq = nextSeq;
        String line = encoder.apply(seq);
        long len = line.getBytes(StandardCharsets.UTF_8).length + 1L;
        if (totalBytes + len > capBytes) {
            return -1;
        }
        write(seq, line, len);
        return seq;
    }

    /** Gap markers are always written (they are tiny), even over the cap. */
    public long appendGap(String reason) throws IOException {
        long seq = nextSeq;
        String line = FrameCodec.gapLine(seq, reason);
        write(seq, line, line.getBytes(StandardCharsets.UTF_8).length + 1L);
        return seq;
    }

    private void write(long seq, String line, long len) throws IOException {
        Segment cur = segments.isEmpty() ? null : segments.get(segments.size() - 1);
        if (cur == null || writer == null || cur.bytes + len > segmentBytes) {
            if (writer != null) {
                writer.close();
                writer = null;
            }
            if (cur == null || cur.bytes + len > segmentBytes || cur.bytes == 0 && cur.first < 0) {
                int n = cur == null ? 0 : cur.n + 1;
                cur = new Segment(n, outboxDir.resolve("segment-" + n + ".jsonl"));
                segments.add(cur);
            }
            writer = Files.newBufferedWriter(cur.path, StandardCharsets.UTF_8,
                    StandardOpenOption.CREATE, StandardOpenOption.APPEND, StandardOpenOption.WRITE);
        }
        writer.write(line);
        writer.write('\n');
        if (cur.first < 0) {
            cur.first = seq;
        }
        cur.last = seq;
        cur.bytes += len;
        totalBytes += len;
        nextSeq = seq + 1;
        if (tail.isEmpty()) {
            tailFirstSeq = seq;
        }
        tail.addLast(line);
        while (tail.size() > TAIL_CACHE_LINES) {
            tail.removeFirst();
            tailFirstSeq++;
        }
        dirty = true;
    }

    /** Flush appended lines to the OS and persist state.json. */
    public void flush() throws IOException {
        if (writer != null) {
            writer.flush();
        }
        if (dirty) {
            saveState();
            dirty = false;
        }
    }

    /**
     * Up to {@code maxLines} contiguous lines starting at {@code fromSeq}, stopping before the total
     * encoded size would exceed {@code maxBytes} (at least one line is returned when available).
     */
    public List<String> read(long fromSeq, int maxLines, long maxBytes) throws IOException {
        List<String> out = new ArrayList<>();
        if (fromSeq >= nextSeq || maxLines <= 0) {
            return out;
        }
        long bytes = 0;
        if (!tail.isEmpty() && fromSeq >= tailFirstSeq) {
            long idx = fromSeq - tailFirstSeq;
            Iterator<String> it = tail.iterator();
            for (long i = 0; i < idx && it.hasNext(); i++) {
                it.next();
            }
            while (it.hasNext() && out.size() < maxLines) {
                String line = it.next();
                long len = line.length() + 1L;
                if (!out.isEmpty() && bytes + len > maxBytes) {
                    break;
                }
                out.add(line);
                bytes += len;
            }
            return out;
        }
        if (writer != null) {
            writer.flush();
        }
        long expect = fromSeq;
        for (Segment s : segments) {
            if (s.last < fromSeq) {
                continue;
            }
            try (BufferedReader r = Files.newBufferedReader(s.path, StandardCharsets.UTF_8)) {
                String line;
                while ((line = r.readLine()) != null) {
                    if (line.isEmpty()) {
                        continue;
                    }
                    long seq = FrameCodec.seqOf(line);
                    if (seq < expect) {
                        continue;
                    }
                    if (seq != expect) {
                        return out;
                    }
                    long len = line.length() + 1L;
                    if (out.size() >= maxLines || (!out.isEmpty() && bytes + len > maxBytes)) {
                        return out;
                    }
                    out.add(line);
                    bytes += len;
                    expect++;
                }
            }
        }
        return out;
    }

    /** Acknowledge everything up to and including {@code seq}; deletes fully-acked segments. */
    public void ack(long seq) throws IOException {
        long upTo = Math.min(seq, nextSeq - 1);
        if (upTo <= ackedSeq) {
            return;
        }
        ackedSeq = upTo;
        while (!tail.isEmpty() && tailFirstSeq <= ackedSeq) {
            tail.removeFirst();
            tailFirstSeq++;
        }
        if (tail.isEmpty()) {
            tailFirstSeq = -1;
        }
        Iterator<Segment> it = segments.iterator();
        while (it.hasNext()) {
            Segment s = it.next();
            if (s.last >= 0 && s.last <= ackedSeq) {
                boolean current = !it.hasNext();
                if (current && writer != null) {
                    writer.close();
                    writer = null;
                }
                Files.deleteIfExists(s.path);
                totalBytes -= s.bytes;
                it.remove();
            }
        }
        saveState();
    }

    private void saveState() throws IOException {
        Files.createDirectories(root);
        JsonObject st = new JsonObject();
        st.addProperty("stream_id", streamId);
        st.addProperty("next_seq", nextSeq);
        st.addProperty("acked_seq", ackedSeq);
        Path tmp = root.resolve("state.json.tmp");
        Files.writeString(tmp, FrameCodec.GSON.toJson(st), StandardCharsets.UTF_8);
        try {
            Files.move(tmp, stateFile, StandardCopyOption.REPLACE_EXISTING, StandardCopyOption.ATOMIC_MOVE);
        } catch (AtomicMoveNotSupportedException ex) {
            Files.move(tmp, stateFile, StandardCopyOption.REPLACE_EXISTING);
        }
    }

    @Override
    public void close() throws IOException {
        flush();
        if (writer != null) {
            writer.close();
            writer = null;
        }
    }
}
