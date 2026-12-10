package com.cultforge.cultbridge.net;

import com.cultforge.cultbridge.core.Aggregator;
import com.cultforge.cultbridge.core.Backoff;
import com.cultforge.cultbridge.core.Endpoint;
import com.cultforge.cultbridge.core.EventQueue;
import com.cultforge.cultbridge.core.EventRecord;
import com.cultforge.cultbridge.core.FrameCodec;
import com.cultforge.cultbridge.core.Outbox;
import com.google.gson.JsonElement;
import com.google.gson.JsonObject;
import org.slf4j.Logger;
import org.slf4j.LoggerFactory;

import java.io.IOException;
import java.net.URI;
import java.net.http.HttpClient;
import java.net.http.WebSocket;
import java.nio.ByteBuffer;
import java.nio.file.Path;
import java.time.Duration;
import java.util.ArrayList;
import java.util.List;
import java.util.UUID;
import java.util.concurrent.CompletableFuture;
import java.util.concurrent.CompletionStage;
import java.util.concurrent.ConcurrentLinkedQueue;
import java.util.concurrent.CountDownLatch;
import java.util.concurrent.TimeUnit;
import java.util.function.Supplier;

/**
 * The single daemon bridge thread: aggregation, outbox I/O, JSON and networking. Nothing here
 * runs on the Minecraft server thread. WebSocket client from {@code java.net.http} (JDK 17).
 */
public final class BridgeClient implements Runnable {
    private static final Logger LOG = LoggerFactory.getLogger("cultbridge");
    public static final int PROTO = 1;
    private static final int MAX_EVENTS_PER_FRAME = 500;
    private static final long MAX_FRAME_BYTES = 200 * 1024;
    private static final long MAX_UNACKED = 20_000;
    private static final long IDLE_TIMEOUT_MS = 45_000;
    private static final long HANDSHAKE_TIMEOUT_MS = 5_000;
    private static final int MAX_INBOUND_CHARS = 4 * 1024 * 1024;

    /** Callbacks into the Minecraft side (all invoked on the bridge thread). */
    public interface Host {
        /** world_id, game_time, mod_version, forge, mc, difficulty, hardcore, catalog_hashes, caps. */
        JsonObject helloInfo();

        void onWelcome(JsonObject config);

        void onAction(JsonObject frame);

        void onQuery(JsonObject frame);

        /** Prepared catalog_chunk frames. */
        List<String> catalogFrames(boolean items, boolean recipes);

        /** True once the server has started (world_id / game_time / catalogs are known). */
        boolean serverReady();
    }

    private final Path endpointFile;
    private final String serverId;
    private final EventQueue queue;
    private final Outbox outbox;
    private final Aggregator aggregator;
    private final Host host;
    private final Backoff backoff = new Backoff();
    private final String bootId = UUID.randomUUID().toString();
    private final ConcurrentLinkedQueue<String> inbound = new ConcurrentLinkedQueue<>();
    private final ConcurrentLinkedQueue<Supplier<String>> outbound = new ConcurrentLinkedQueue<>();
    private final ConcurrentLinkedQueue<String> durableIn = new ConcurrentLinkedQueue<>();
    private final List<String> durablePending = new ArrayList<>();
    private final TokenBucket sendBucket = new TokenBucket(40, 80);

    private volatile boolean running = true;
    private volatile boolean socketClosed;
    private volatile long lastInboundMs;
    private volatile String state = "disconnected";
    private volatile CountDownLatch stopLatch;
    private volatile boolean finalStop;
    private boolean stoppingSent;
    private WebSocket ws;
    private boolean welcomed;
    private long sendCursor = 1;
    private long ackSeq;
    private long nextConnectAt;
    private long capDropped;
    private long droppedTotal;
    private Thread thread;

    public BridgeClient(Path endpointFile, String serverId, EventQueue queue, Outbox outbox, Host host) {
        this.endpointFile = endpointFile;
        this.serverId = serverId;
        this.queue = queue;
        this.outbox = outbox;
        this.aggregator = new Aggregator(500);
        this.host = host;
    }

    public void start() {
        thread = new Thread(this, "CultBridge");
        thread.setDaemon(true);
        thread.start();
    }

    public String bootId() {
        return bootId;
    }

    public String state() {
        return state;
    }

    public long droppedTotal() {
        return droppedTotal;
    }

    public boolean isWelcomed() {
        return welcomed && !socketClosed;
    }

    /** Thread-safe: queue an already-encoded frame (action/query results). */
    public void sendLater(String frame) {
        outbound.offer(() -> frame);
    }

    /** Thread-safe: queue a frame encoded lazily on the bridge thread (off the server thread). */
    public void sendLater(Supplier<String> encoder) {
        outbound.offer(encoder);
    }

    /** Thread-safe: a player save made these idempotency keys durable. */
    public void markDurable(String key) {
        durableIn.offer(key);
    }

    /**
     * Called from the server thread on ServerStopping (finalStop=false: flush + server_stopping)
     * or ServerStopped (finalStop=true: flush + close). Waits at most {@code timeoutMs}.
     */
    public void flushAndSignal(boolean finalStopRequested, long timeoutMs) {
        CountDownLatch latch = new CountDownLatch(1);
        this.finalStop = finalStopRequested;
        this.stopLatch = latch;
        try {
            latch.await(timeoutMs, TimeUnit.MILLISECONDS);
        } catch (InterruptedException ex) {
            Thread.currentThread().interrupt();
        }
    }

    @Override
    public void run() {
        LOG.info("CultBridge bridge thread started (boot_id={})", bootId);
        while (running) {
            try {
                loopOnce();
            } catch (InterruptedException ex) {
                Thread.currentThread().interrupt();
                break;
            } catch (Exception ex) {
                LOG.warn("CultBridge bridge loop error: {}", ex.toString());
                disconnect("error");
                sleepQuiet(250);
            }
        }
        try {
            outbox.close();
        } catch (IOException ex) {
            LOG.warn("CultBridge outbox close failed: {}", ex.toString());
        }
        LOG.info("CultBridge bridge thread stopped");
    }

    private void loopOnce() throws Exception {
        long now = System.currentTimeMillis();
        pumpEvents(now);
        if (ws == null && now >= nextConnectAt && host.serverReady() && running) {
            connect();
        }
        if (ws != null) {
            if (socketClosed) {
                disconnect("closed by peer");
            } else {
                processInbound();
                if (welcomed) {
                    sendOutbound();
                    sendDurable();
                    sendEvents(false);
                }
                if (ws != null && System.currentTimeMillis() - lastInboundMs > IDLE_TIMEOUT_MS) {
                    disconnect("idle timeout");
                }
            }
        }
        CountDownLatch latch = stopLatch;
        if (latch != null) {
            handleStop(latch);
        }
    }

    // --- events -> outbox -------------------------------------------------------------------

    private void pumpEvents(long now) throws Exception {
        List<EventRecord> batch = new ArrayList<>();
        EventRecord first = queue.poll(ws == null ? 50 : 20);
        if (first != null) {
            batch.add(first);
            queue.drainTo(batch, 2_000);
        }
        for (EventRecord r : batch) {
            for (EventRecord ready : aggregator.offer(r, now)) {
                appendRecord(ready);
            }
        }
        for (EventRecord ready : aggregator.flushDue(now)) {
            appendRecord(ready);
        }
        long dropped = queue.takeDropped();
        if (dropped > 0) {
            droppedTotal += dropped;
            outbox.appendGap("queue_full");
            LOG.warn("CultBridge event queue full: {} events dropped (gap recorded)", dropped);
        }
        if (capDropped > 0 && outbox.totalBytes() < Outbox.DEFAULT_CAP_BYTES - 1024 * 1024) {
            outbox.appendGap("outbox_cap");
            LOG.warn("CultBridge outbox cap: {} events dropped (gap recorded)", capDropped);
            capDropped = 0;
        }
        outbox.flush();
    }

    private void appendRecord(EventRecord r) throws IOException {
        long seq = outbox.append(s -> FrameCodec.eventLine(s, r));
        if (seq < 0) {
            capDropped++;
            droppedTotal++;
            state = "degraded";
        }
    }

    // --- connection -----------------------------------------------------------------------

    private void connect() {
        Endpoint ep;
        try {
            ep = Endpoint.read(endpointFile, serverId);
        } catch (Exception ex) {
            scheduleReconnect("endpoint unavailable: " + ex.getMessage());
            return;
        }
        state = "connecting";
        socketClosed = false;
        inbound.clear();
        try {
            HttpClient http = HttpClient.newBuilder().connectTimeout(Duration.ofSeconds(5)).build();
            ws = http.newWebSocketBuilder()
                    .connectTimeout(Duration.ofSeconds(5))
                    .buildAsync(URI.create(ep.uri()), new Listener())
                    .get(10, TimeUnit.SECONDS);
        } catch (Exception ex) {
            ws = null;
            scheduleReconnect("connect failed: " + rootMessage(ex));
            return;
        }
        lastInboundMs = System.currentTimeMillis();
        JsonObject hello = host.helloInfo();
        hello.addProperty("t", "hello");
        hello.addProperty("proto", PROTO);
        hello.addProperty("server_id", ep.serverId);
        hello.addProperty("token", ep.token);
        hello.addProperty("boot_id", bootId);
        hello.addProperty("stream_id", outbox.streamId());
        hello.addProperty("next_seq", outbox.nextSeq());
        hello.addProperty("pid", ProcessHandle.current().pid());
        if (!send(FrameCodec.GSON.toJson(hello))) {
            return;
        }
        long deadline = System.currentTimeMillis() + HANDSHAKE_TIMEOUT_MS;
        String reply = null;
        while (System.currentTimeMillis() < deadline && !socketClosed) {
            reply = inbound.poll();
            if (reply != null) {
                break;
            }
            sleepQuiet(10);
        }
        if (reply == null) {
            disconnect(socketClosed ? "closed during handshake" : "handshake timeout");
            return;
        }
        JsonObject frame;
        try {
            frame = FrameCodec.parse(reply);
        } catch (RuntimeException ex) {
            disconnect("bad handshake reply");
            return;
        }
        String t = FrameCodec.str(frame, "t", "");
        if ("reject".equals(t)) {
            String reason = FrameCodec.str(frame, "reason", "unknown");
            LOG.warn("CultBridge rejected by CultAgent: {}", reason);
            disconnect("rejected: " + reason);
            return;
        }
        if (!"welcome".equals(t)) {
            disconnect("unexpected handshake frame " + t);
            return;
        }
        onWelcome(frame);
    }

    private void onWelcome(JsonObject frame) {
        long agentAck = Math.max(0, FrameCodec.num(frame, "ack_seq", 0));
        try {
            outbox.ack(agentAck);
        } catch (IOException ex) {
            LOG.warn("CultBridge outbox ack failed: {}", ex.toString());
        }
        ackSeq = agentAck;
        sendCursor = agentAck + 1;
        long firstAvail = outbox.firstAvailableSeq();
        JsonElement cfg = frame.get("config");
        if (cfg != null && cfg.isJsonObject()) {
            JsonObject config = cfg.getAsJsonObject();
            aggregator.setWindowMs(FrameCodec.num(config, "aggregate_ms", 500));
            host.onWelcome(config);
        }
        welcomed = true;
        state = "connected";
        backoff.reset();
        LOG.info("CultBridge connected (ack_seq={}, next_seq={})", agentAck, outbox.nextSeq());
        if (sendCursor < firstAvail) {
            // CultAgent is behind what we still hold (e.g. its database was reset).
            send(FrameCodec.gapFrame(sendCursor, firstAvail - 1, "outbox_lost"));
            sendCursor = firstAvail;
        }
        JsonElement need = frame.get("need");
        if (need != null && need.isJsonObject()) {
            JsonObject n = need.getAsJsonObject();
            sendCatalogs(FrameCodec.bool(n, "items", false), FrameCodec.bool(n, "recipes", false));
        }
    }

    private void sendCatalogs(boolean items, boolean recipes) {
        if (!items && !recipes) {
            return;
        }
        for (String chunk : host.catalogFrames(items, recipes)) {
            sendBucket.take();
            if (!send(chunk)) {
                return;
            }
        }
    }

    private void processInbound() {
        String text;
        int handled = 0;
        while (handled < 200 && (text = inbound.poll()) != null) {
            handled++;
            JsonObject frame;
            try {
                frame = FrameCodec.parse(text);
            } catch (RuntimeException ex) {
                LOG.warn("CultBridge ignoring malformed frame from CultAgent");
                continue;
            }
            String t = FrameCodec.str(frame, "t", "");
            switch (t) {
                case "ack" -> onAck(FrameCodec.num(frame, "seq", -1));
                case "action" -> host.onAction(frame);
                case "query" -> host.onQuery(frame);
                case "need" -> sendCatalogs(FrameCodec.bool(frame, "items", false),
                        FrameCodec.bool(frame, "recipes", false));
                case "ping" -> send(FrameCodec.simple("pong"));
                case "config" -> {
                    JsonElement cfg = frame.get("config");
                    if (cfg != null && cfg.isJsonObject()) {
                        aggregator.setWindowMs(FrameCodec.num(cfg.getAsJsonObject(), "aggregate_ms", 500));
                        host.onWelcome(cfg.getAsJsonObject());
                    }
                }
                case "welcome" -> onWelcome(frame);
                case "reject" -> disconnect("rejected: " + FrameCodec.str(frame, "reason", "unknown"));
                default -> {
                    // pong and unknown frames are ignored (forward compatible)
                }
            }
            if (ws == null) {
                return;
            }
        }
    }

    private void onAck(long seq) {
        if (seq < 0) {
            return;
        }
        if (seq <= ackSeq && seq + 1 < sendCursor) {
            // Non-advancing ack while we have sent more: CultAgent refused a frame -> resend.
            sendCursor = seq + 1;
        }
        if (seq > ackSeq) {
            ackSeq = Math.min(seq, outbox.nextSeq() - 1);
            try {
                outbox.ack(ackSeq);
            } catch (IOException ex) {
                LOG.warn("CultBridge outbox ack failed: {}", ex.toString());
            }
        }
        if (sendCursor <= ackSeq) {
            sendCursor = ackSeq + 1;
        }
    }

    private void sendOutbound() {
        Supplier<String> next;
        int n = 0;
        while (n < 64 && (next = outbound.poll()) != null) {
            String frame;
            try {
                frame = next.get();
            } catch (RuntimeException ex) {
                LOG.warn("CultBridge failed to encode a result frame: {}", ex.toString());
                continue;
            }
            sendBucket.take();
            if (!send(frame)) {
                return;
            }
            n++;
        }
    }

    private void sendDurable() {
        String key;
        while ((key = durableIn.poll()) != null) {
            durablePending.add(key);
        }
        while (!durablePending.isEmpty() && ws != null) {
            List<String> chunk = new ArrayList<>(durablePending.subList(0, Math.min(512, durablePending.size())));
            sendBucket.take();
            if (!send(FrameCodec.durableFrame(chunk))) {
                return; // kept for the next connection
            }
            durablePending.subList(0, chunk.size()).clear();
        }
    }

    private void sendEvents(boolean drainAll) throws IOException {
        int frames = 0;
        while (ws != null && sendCursor < outbox.nextSeq()) {
            if (!drainAll && (frames >= 20 || sendCursor - ackSeq > MAX_UNACKED)) {
                return;
            }
            List<String> lines = outbox.read(sendCursor, MAX_EVENTS_PER_FRAME, MAX_FRAME_BYTES);
            if (lines.isEmpty()) {
                long firstAvail = outbox.firstAvailableSeq();
                if (sendCursor < firstAvail) {
                    sendBucket.take();
                    if (!send(FrameCodec.gapFrame(sendCursor, firstAvail - 1, "outbox_lost"))) {
                        return;
                    }
                    sendCursor = firstAvail;
                    continue;
                }
                return;
            }
            String gapReason = FrameCodec.gapReason(lines.get(0));
            sendBucket.take();
            if (gapReason != null) {
                long seq = FrameCodec.seqOf(lines.get(0));
                if (!send(FrameCodec.gapFrame(seq, seq, gapReason))) {
                    return;
                }
                sendCursor = seq + 1;
            } else {
                List<String> events = new ArrayList<>(lines.size());
                for (String line : lines) {
                    if (FrameCodec.gapReason(line) != null) {
                        break;
                    }
                    events.add(line);
                }
                if (!send(FrameCodec.eventsFrame(events))) {
                    return;
                }
                sendCursor = FrameCodec.seqOf(events.get(events.size() - 1)) + 1;
            }
            frames++;
        }
    }

    // --- shutdown ---------------------------------------------------------------------------

    private void handleStop(CountDownLatch latch) throws Exception {
        long now = System.currentTimeMillis();
        List<EventRecord> rest = new ArrayList<>();
        queue.drainTo(rest, Integer.MAX_VALUE);
        for (EventRecord r : rest) {
            for (EventRecord ready : aggregator.offer(r, now)) {
                appendRecord(ready);
            }
        }
        for (EventRecord ready : aggregator.flushAll()) {
            appendRecord(ready);
        }
        outbox.flush();
        if (ws != null && welcomed && !socketClosed) {
            sendOutbound();
            sendDurable();
            sendEvents(true);
            if (!stoppingSent) {
                stoppingSent = send(FrameCodec.simple("server_stopping"));
            }
        }
        stopLatch = null;
        if (finalStop) {
            running = false;
            if (ws != null) {
                try {
                    ws.sendClose(WebSocket.NORMAL_CLOSURE, "server stopped").get(1, TimeUnit.SECONDS);
                } catch (Exception ignored) {
                    // best effort
                }
                ws = null;
            }
        }
        latch.countDown();
    }

    // --- low level --------------------------------------------------------------------------

    private boolean send(String text) {
        WebSocket socket = ws;
        if (socket == null || socketClosed) {
            return false;
        }
        try {
            socket.sendText(text, true).get(10, TimeUnit.SECONDS);
            return true;
        } catch (Exception ex) {
            disconnect("send failed: " + rootMessage(ex));
            return false;
        }
    }

    private void disconnect(String reason) {
        boolean was = ws != null;
        WebSocket socket = ws;
        ws = null;
        welcomed = false;
        // Undelivered action/query results are dropped: CultAgent re-dispatches the same keys.
        outbound.clear();
        if (socket != null) {
            try {
                socket.abort();
            } catch (Exception ignored) {
                // already gone
            }
        }
        scheduleReconnect(reason);
        if (was) {
            LOG.info("CultBridge disconnected: {}", reason);
        }
    }

    private void scheduleReconnect(String reason) {
        state = "disconnected";
        long delay = backoff.nextDelayMs();
        nextConnectAt = System.currentTimeMillis() + delay;
        if (backoff.attempts() <= 1 || backoff.attempts() % 20 == 0) {
            LOG.debug("CultBridge reconnect in {} ms ({})", delay, reason);
        }
    }

    private static String rootMessage(Throwable ex) {
        Throwable t = ex;
        while (t.getCause() != null && t.getCause() != t) {
            t = t.getCause();
        }
        return t.getClass().getSimpleName() + (t.getMessage() == null ? "" : ": " + t.getMessage());
    }

    private static void sleepQuiet(long ms) {
        try {
            Thread.sleep(ms);
        } catch (InterruptedException ex) {
            Thread.currentThread().interrupt();
        }
    }

    private final class Listener implements WebSocket.Listener {
        private final StringBuilder buf = new StringBuilder();

        @Override
        public void onOpen(WebSocket webSocket) {
            webSocket.request(1);
        }

        @Override
        public CompletionStage<?> onText(WebSocket webSocket, CharSequence data, boolean last) {
            lastInboundMs = System.currentTimeMillis();
            if (buf.length() + data.length() > MAX_INBOUND_CHARS) {
                buf.setLength(0);
                socketClosed = true;
                webSocket.abort();
                return null;
            }
            buf.append(data);
            if (last) {
                inbound.offer(buf.toString());
                buf.setLength(0);
            }
            webSocket.request(1);
            return null;
        }

        @Override
        public CompletionStage<?> onBinary(WebSocket webSocket, ByteBuffer data, boolean last) {
            webSocket.request(1); // binary frames are not part of the protocol
            return null;
        }

        @Override
        public CompletionStage<?> onPing(WebSocket webSocket, ByteBuffer message) {
            // The JDK replies with a Pong automatically; we only track liveness.
            lastInboundMs = System.currentTimeMillis();
            webSocket.request(1);
            return null;
        }

        @Override
        public CompletionStage<?> onPong(WebSocket webSocket, ByteBuffer message) {
            lastInboundMs = System.currentTimeMillis();
            webSocket.request(1);
            return null;
        }

        @Override
        public CompletionStage<?> onClose(WebSocket webSocket, int statusCode, String reason) {
            socketClosed = true;
            if (statusCode != WebSocket.NORMAL_CLOSURE) {
                LOG.info("CultBridge socket closed by CultAgent ({}: {})", statusCode, reason);
            }
            return CompletableFuture.completedFuture(null);
        }

        @Override
        public void onError(WebSocket webSocket, Throwable error) {
            socketClosed = true;
        }
    }

    /** Client-side frame pacing below CultAgent's 50 frames/s limit. */
    static final class TokenBucket {
        private final double ratePerMs;
        private final double burst;
        private double tokens;
        private long last = System.nanoTime();

        TokenBucket(double perSecond, double burst) {
            this.ratePerMs = perSecond / 1000.0;
            this.burst = burst;
            this.tokens = burst;
        }

        void take() {
            while (true) {
                long now = System.nanoTime();
                tokens = Math.min(burst, tokens + (now - last) / 1_000_000.0 * ratePerMs);
                last = now;
                if (tokens >= 1) {
                    tokens -= 1;
                    return;
                }
                sleepQuiet(Math.max(1, (long) ((1 - tokens) / ratePerMs)));
            }
        }
    }
}
