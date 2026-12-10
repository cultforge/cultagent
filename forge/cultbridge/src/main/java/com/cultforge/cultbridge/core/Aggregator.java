package com.cultforge.cultbridge.core;

import java.util.ArrayList;
import java.util.Iterator;
import java.util.LinkedHashMap;
import java.util.List;
import java.util.Map;

/**
 * Coalesces {@code item_collected} records per (player, item, source) for a window
 * (default 500 ms). Non-aggregatable records pass straight through, but first flush any pending
 * aggregate of the same player so per-player order is preserved (pickup before leave).
 * Bridge thread only; not thread-safe.
 */
public final class Aggregator {
    public static final int MAX_COUNT = 100_000;

    private static final class Pending {
        final EventRecord first;
        final long openedAt;
        long count;

        Pending(EventRecord first, long openedAt) {
            this.first = first;
            this.openedAt = openedAt;
            this.count = first.count();
        }
    }

    private final LinkedHashMap<String, Pending> pending = new LinkedHashMap<>();
    private volatile long windowMs;

    public Aggregator(long windowMs) {
        this.windowMs = windowMs;
    }

    public void setWindowMs(long windowMs) {
        this.windowMs = Math.max(0, Math.min(10_000, windowMs));
    }

    public long windowMs() {
        return windowMs;
    }

    /** Offer a record; returns the records that are ready to be appended now, in order. */
    public List<EventRecord> offer(EventRecord record, long nowMs) {
        List<EventRecord> out = new ArrayList<>();
        if (record.isAggregatable() && windowMs > 0) {
            String key = record.aggregateKey();
            Pending p = pending.get(key);
            if (p == null) {
                pending.put(key, new Pending(record, nowMs));
            } else {
                p.count += record.count();
                if (p.count >= MAX_COUNT) {
                    pending.remove(key);
                    out.add(materialize(p));
                }
            }
            return out;
        }
        if (record.uuid != null) {
            flushPlayer(record.uuid, out);
        }
        out.add(record);
        return out;
    }

    /** Records whose window has elapsed. */
    public List<EventRecord> flushDue(long nowMs) {
        List<EventRecord> out = new ArrayList<>();
        Iterator<Map.Entry<String, Pending>> it = pending.entrySet().iterator();
        while (it.hasNext()) {
            Pending p = it.next().getValue();
            if (nowMs - p.openedAt >= windowMs) {
                it.remove();
                out.add(materialize(p));
            }
        }
        return out;
    }

    public List<EventRecord> flushAll() {
        List<EventRecord> out = new ArrayList<>();
        for (Pending p : pending.values()) {
            out.add(materialize(p));
        }
        pending.clear();
        return out;
    }

    public int pendingCount() {
        return pending.size();
    }

    private void flushPlayer(String uuid, List<EventRecord> out) {
        Iterator<Map.Entry<String, Pending>> it = pending.entrySet().iterator();
        while (it.hasNext()) {
            Pending p = it.next().getValue();
            if (uuid.equals(p.first.uuid)) {
                it.remove();
                out.add(materialize(p));
            }
        }
    }

    private static EventRecord materialize(Pending p) {
        Map<String, Object> data = new LinkedHashMap<>(p.first.data);
        data.put("count", (int) Math.min(MAX_COUNT, p.count));
        return p.first.withData(data);
    }
}
