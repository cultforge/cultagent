package com.cultforge.cultbridge.core;

import java.util.Collections;
import java.util.LinkedHashMap;
import java.util.Map;

/**
 * Tiny immutable event record built on the server thread. Everything heavier (aggregation,
 * JSON, disk, network) happens on the bridge thread.
 */
public final class EventRecord {
    public final String type;
    public final long ts;
    public final String uuid;
    public final String name;
    public final String gm;
    public final int op;
    public final String dim;
    public final Map<String, Object> data;

    public EventRecord(String type, long ts, String uuid, String name, String gm, int op, String dim,
                       Map<String, Object> data) {
        this.type = type;
        this.ts = ts;
        this.uuid = uuid;
        this.name = name;
        this.gm = gm;
        this.op = op;
        this.dim = dim;
        this.data = data == null ? Collections.emptyMap() : data;
    }

    public static Map<String, Object> data(Object... kv) {
        Map<String, Object> map = new LinkedHashMap<>();
        for (int i = 0; i + 1 < kv.length; i += 2) {
            if (kv[i + 1] != null) {
                map.put((String) kv[i], kv[i + 1]);
            }
        }
        return map;
    }

    public EventRecord withData(Map<String, Object> newData) {
        return new EventRecord(type, ts, uuid, name, gm, op, dim, newData);
    }

    public boolean isAggregatable() {
        return "item_collected".equals(type);
    }

    /** Aggregation key: player + item + source. */
    public String aggregateKey() {
        return uuid + "|" + data.get("item") + "|" + data.get("source");
    }

    public int count() {
        Object c = data.get("count");
        return c instanceof Number ? ((Number) c).intValue() : 0;
    }

    @Override
    public String toString() {
        return "EventRecord{" + type + " " + uuid + " " + data + "}";
    }
}
