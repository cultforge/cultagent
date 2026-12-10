package com.cultforge.cultbridge.core;

import java.util.Collections;
import java.util.List;
import java.util.Set;
import java.util.concurrent.ArrayBlockingQueue;
import java.util.concurrent.TimeUnit;
import java.util.concurrent.atomic.AtomicLong;

/**
 * Bounded hand-off from the server thread to the bridge thread. Producers only ever call
 * {@link #offer} (never blocks); a full queue increments a drop counter that the bridge thread
 * turns into a single {@code gap} marker.
 */
public final class EventQueue {
    public static final int CAPACITY = 10_000;
    /** Always delivered regardless of subscriptions. */
    public static final Set<String> ALWAYS_ON = Set.of("player_join", "player_leave", "player_command");
    /** Default subscriptions until the first welcome arrives. */
    public static final Set<String> DEFAULT_SUBSCRIPTIONS = Set.of(
            "player_join", "player_leave", "player_command", "item_collected", "item_dropped",
            "block_broken");

    private final ArrayBlockingQueue<EventRecord> queue;
    private final AtomicLong dropped = new AtomicLong();
    private volatile Set<String> subscriptions = DEFAULT_SUBSCRIPTIONS;

    public EventQueue(int capacity) {
        this.queue = new ArrayBlockingQueue<>(capacity);
    }

    public EventQueue() {
        this(CAPACITY);
    }

    /** One volatile read: handlers return immediately for unsubscribed types. */
    public boolean wants(String type) {
        return ALWAYS_ON.contains(type) || subscriptions.contains(type);
    }

    public void setSubscriptions(Set<String> subs) {
        this.subscriptions = Collections.unmodifiableSet(subs);
    }

    public Set<String> subscriptions() {
        return subscriptions;
    }

    public void offer(EventRecord record) {
        if (!queue.offer(record)) {
            dropped.incrementAndGet();
        }
    }

    public EventRecord poll(long timeoutMs) throws InterruptedException {
        return queue.poll(timeoutMs, TimeUnit.MILLISECONDS);
    }

    public int drainTo(List<EventRecord> out, int max) {
        return queue.drainTo(out, max);
    }

    /** Returns and resets the number of records dropped since the last call. */
    public long takeDropped() {
        return dropped.getAndSet(0);
    }

    public int size() {
        return queue.size();
    }
}
