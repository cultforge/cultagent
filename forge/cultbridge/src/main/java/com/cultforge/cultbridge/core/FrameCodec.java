package com.cultforge.cultbridge.core;

import com.google.gson.Gson;
import com.google.gson.GsonBuilder;
import com.google.gson.JsonArray;
import com.google.gson.JsonElement;
import com.google.gson.JsonObject;
import com.google.gson.JsonParser;

import java.util.Collection;
import java.util.List;
import java.util.Map;

/**
 * JSON encoding of protocol frames (see docs/automation/protocol.md). Outbox lines are stored
 * already encoded as protocol event items so a replay is a plain concatenation.
 */
public final class FrameCodec {
    public static final Gson GSON = new GsonBuilder().disableHtmlEscaping().create();
    private static final String SEQ_PREFIX = "{\"seq\":";

    private FrameCodec() {
    }

    /** One outbox line == one protocol event item. */
    public static String eventLine(long seq, EventRecord r) {
        JsonObject o = new JsonObject();
        o.addProperty("seq", seq);
        o.addProperty("ts", r.ts);
        o.addProperty("type", r.type);
        if (r.uuid != null) {
            JsonObject p = new JsonObject();
            p.addProperty("uuid", r.uuid);
            p.addProperty("name", r.name == null ? "" : truncate(r.name, 32));
            if (r.gm != null) {
                p.addProperty("gm", r.gm);
            }
            if (r.op >= 0) {
                p.addProperty("op", r.op);
            }
            o.add("player", p);
        }
        if (r.dim != null) {
            o.addProperty("dim", r.dim);
        }
        o.add("data", GSON.toJsonTree(r.data));
        return GSON.toJson(o);
    }

    /** Outbox line standing for a gap (dropped events); consumes one seq. */
    public static String gapLine(long seq, String reason) {
        return SEQ_PREFIX + seq + ",\"gap\":\"" + reason + "\"}";
    }

    public static long seqOf(String line) {
        if (!line.startsWith(SEQ_PREFIX)) {
            throw new IllegalArgumentException("not an outbox line");
        }
        int i = SEQ_PREFIX.length();
        int j = i;
        while (j < line.length() && Character.isDigit(line.charAt(j))) {
            j++;
        }
        return Long.parseLong(line.substring(i, j));
    }

    /** Reason if this line is a gap marker, else null. */
    public static String gapReason(String line) {
        long seq = seqOf(line);
        String prefix = SEQ_PREFIX + seq + ",\"gap\":\"";
        if (!line.startsWith(prefix)) {
            return null;
        }
        int end = line.indexOf('"', prefix.length());
        return end < 0 ? "unknown" : line.substring(prefix.length(), end);
    }

    /** {"t":"events",...} for contiguous lines (caller guarantees no gap lines inside). */
    public static String eventsFrame(List<String> lines) {
        long from = seqOf(lines.get(0));
        long to = seqOf(lines.get(lines.size() - 1));
        StringBuilder sb = new StringBuilder(64 + lines.size() * 160);
        sb.append("{\"t\":\"events\",\"from\":").append(from).append(",\"to\":").append(to)
                .append(",\"items\":[");
        for (int i = 0; i < lines.size(); i++) {
            if (i > 0) {
                sb.append(',');
            }
            sb.append(lines.get(i));
        }
        return sb.append("]}").toString();
    }

    public static String gapFrame(long from, long to, String reason) {
        JsonObject o = new JsonObject();
        o.addProperty("t", "gap");
        o.addProperty("from", from);
        o.addProperty("to", to);
        o.addProperty("reason", reason);
        return GSON.toJson(o);
    }

    public static String simple(String type) {
        return "{\"t\":\"" + type + "\"}";
    }

    public static String durableFrame(Collection<String> keys) {
        JsonObject o = new JsonObject();
        o.addProperty("t", "durable");
        JsonArray arr = new JsonArray();
        for (String k : keys) {
            arr.add(k);
        }
        o.add("keys", arr);
        return GSON.toJson(o);
    }

    public static String actionResult(String key, String status, boolean retryable, String code,
                                      boolean durable, Map<String, Object> detail) {
        JsonObject o = new JsonObject();
        o.addProperty("t", "action_result");
        o.addProperty("key", key);
        o.addProperty("status", status);
        o.addProperty("retryable", retryable);
        if (code != null) {
            o.addProperty("code", code);
        }
        o.addProperty("durable", durable);
        o.add("detail", detail == null ? new JsonObject() : GSON.toJsonTree(detail));
        return GSON.toJson(o);
    }

    public static String queryResult(String id, boolean ok, Object data) {
        JsonObject o = new JsonObject();
        o.addProperty("t", "query_result");
        o.addProperty("id", id);
        o.addProperty("ok", ok);
        o.add("data", data == null ? new JsonObject() : GSON.toJsonTree(data));
        return GSON.toJson(o);
    }

    public static String catalogChunk(String kind, String hash, int i, int n, String gzB64) {
        JsonObject o = new JsonObject();
        o.addProperty("t", "catalog_chunk");
        o.addProperty("kind", kind);
        o.addProperty("hash", hash);
        o.addProperty("i", i);
        o.addProperty("n", n);
        o.addProperty("gz_b64", gzB64);
        return GSON.toJson(o);
    }

    public static JsonObject parse(String text) {
        JsonElement el = JsonParser.parseString(text);
        if (!el.isJsonObject()) {
            throw new IllegalArgumentException("frame is not an object");
        }
        return el.getAsJsonObject();
    }

    public static String str(JsonObject o, String key, String dflt) {
        JsonElement el = o.get(key);
        return el == null || el.isJsonNull() || !el.isJsonPrimitive() ? dflt : el.getAsString();
    }

    public static long num(JsonObject o, String key, long dflt) {
        JsonElement el = o.get(key);
        if (el == null || !el.isJsonPrimitive() || !el.getAsJsonPrimitive().isNumber()) {
            return dflt;
        }
        return el.getAsLong();
    }

    public static boolean bool(JsonObject o, String key, boolean dflt) {
        JsonElement el = o.get(key);
        if (el == null || !el.isJsonPrimitive() || !el.getAsJsonPrimitive().isBoolean()) {
            return dflt;
        }
        return el.getAsBoolean();
    }

    public static String truncate(String s, int max) {
        return s.length() <= max ? s : s.substring(0, max);
    }
}
