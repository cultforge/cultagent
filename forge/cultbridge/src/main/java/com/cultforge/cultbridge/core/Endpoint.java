package com.cultforge.cultbridge.core;

import com.google.gson.JsonObject;

import java.io.IOException;
import java.nio.charset.StandardCharsets;
import java.nio.file.Files;
import java.nio.file.Path;

/** Endpoint file written by CultAgent: {proto, host, port, token, server_id, issued_at}. */
public final class Endpoint {
    public final String host;
    public final int port;
    public final String token;
    public final String serverId;

    private Endpoint(String host, int port, String token, String serverId) {
        this.host = host;
        this.port = port;
        this.token = token;
        this.serverId = serverId;
    }

    /** Re-read on every connection attempt so token rotation / agent restarts are transparent. */
    public static Endpoint read(Path file, String expectedServerId) throws IOException {
        if (Files.size(file) > 16 * 1024) {
            throw new IOException("endpoint file too large");
        }
        JsonObject o = FrameCodec.parse(Files.readString(file, StandardCharsets.UTF_8));
        String host = FrameCodec.str(o, "host", "127.0.0.1");
        long port = FrameCodec.num(o, "port", -1);
        String token = FrameCodec.str(o, "token", null);
        String serverId = FrameCodec.str(o, "server_id", null);
        if (!"127.0.0.1".equals(host) && !"localhost".equals(host) && !"::1".equals(host)) {
            throw new IOException("endpoint host is not loopback");
        }
        if (port <= 0 || port > 65535 || token == null || serverId == null) {
            throw new IOException("endpoint file incomplete");
        }
        if (expectedServerId != null && !expectedServerId.isEmpty() && !expectedServerId.equals(serverId)) {
            throw new IOException("endpoint server_id mismatch");
        }
        return new Endpoint(host, (int) port, token, serverId);
    }

    public String uri() {
        String h = host.contains(":") ? "[" + host + "]" : host;
        return "ws://" + h + ":" + port + "/bridge/v1";
    }

    @Override
    public String toString() {
        // Never print the token.
        return "Endpoint{" + uri() + " server=" + serverId + "}";
    }
}
