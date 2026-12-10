package com.cultforge.cultbridge.mc;

import com.cultforge.cultbridge.CultBridge;
import com.cultforge.cultbridge.core.CommandGate;
import com.cultforge.cultbridge.core.EventQueue;
import com.cultforge.cultbridge.core.EventRecord;
import com.cultforge.cultbridge.core.FrameCodec;
import com.cultforge.cultbridge.core.Outbox;
import com.cultforge.cultbridge.net.BridgeClient;
import com.google.gson.JsonArray;
import com.google.gson.JsonElement;
import com.google.gson.JsonObject;
import com.mojang.logging.LogUtils;
import net.minecraft.server.MinecraftServer;
import net.minecraftforge.versions.forge.ForgeVersion;
import org.slf4j.Logger;

import java.nio.file.Path;
import java.util.ArrayList;
import java.util.Collections;
import java.util.HashMap;
import java.util.HashSet;
import java.util.LinkedHashSet;
import java.util.List;
import java.util.Map;
import java.util.Set;
import java.util.UUID;
import java.util.concurrent.CopyOnWriteArrayList;
import java.util.function.Consumer;

/** Shared state between the server thread (handlers, actions) and the bridge thread. */
public final class BridgeRuntime implements BridgeClient.Host {
    private static final Logger LOG = LogUtils.getLogger();
    public static final List<String> CAPS = List.of(
            "give_items", "remove_items", "message", "add_xp", "set_xp_level", "teleport", "run_command",
            "query", "catalog");

    private static volatile BridgeRuntime instance;

    public final EventQueue queue = new EventQueue();
    private volatile BridgeClient client;
    private final boolean testMode;
    private volatile MinecraftServer server;
    private volatile CommandGate gate = CommandGate.defaults();
    private volatile boolean forceSave = true;
    private volatile boolean ready;
    private volatile String worldId;
    private volatile Catalog.Result catalog;

    /** Server thread only. */
    final Map<UUID, Set<String>> pendingDurable = new HashMap<>();
    /** Online player UUIDs (written on the server thread, read by the bridge thread for hello). */
    final Set<String> online = java.util.concurrent.ConcurrentHashMap.newKeySet();
    /** Server thread only. */
    final Map<UUID, Long> sessionStart = new HashMap<>();
    /** Server thread only. */
    final Map<UUID, Long> lastPlayerCommand = new HashMap<>();

    /** Test hooks (GameTests): captured events and action results. */
    public final List<EventRecord> captured = new CopyOnWriteArrayList<>();
    private volatile Consumer<String> resultSink;

    private BridgeRuntime(boolean testMode) {
        this.testMode = testMode;
    }

    public static BridgeRuntime get() {
        return instance;
    }

    public static BridgeRuntime live(Path serverDir, Path endpointFile, String serverId) {
        try {
            Outbox outbox = Outbox.open(serverDir.resolve("cultbridge"));
            BridgeRuntime rt = new BridgeRuntime(false);
            rt.client = new BridgeClient(endpointFile, serverId, rt.queue, outbox, rt);
            instance = rt;
            rt.client.start();
            return rt;
        } catch (Exception ex) {
            LOG.error("CultBridge failed to initialise (staying dormant): {}", ex.toString());
            return null;
        }
    }

    public static BridgeRuntime testMode(Path serverDir) {
        BridgeRuntime rt = new BridgeRuntime(true);
        instance = rt;
        return rt;
    }

    // ---------------------------------------------------------------------------------------
    // Server-thread side
    // ---------------------------------------------------------------------------------------

    public void emit(EventRecord record) {
        if (testMode) {
            captured.add(record);
            return;
        }
        queue.offer(record);
    }

    public boolean wants(String type) {
        return queue.wants(type);
    }

    public MinecraftServer server() {
        return server;
    }

    /** GameTests: make sure the server is known even if ServerStartedEvent ordering differs. */
    public void ensureServer(MinecraftServer srv) {
        if (server == null) {
            server = srv;
        }
    }

    public void onServerStarted(MinecraftServer srv) {
        this.server = srv;
        this.worldId = WorldData.get(srv).worldId();
        Catalog.Snapshot snap = Catalog.capture(srv);
        Thread t = new Thread(() -> {
            try {
                this.catalog = Catalog.encode(snap);
            } catch (Exception ex) {
                LOG.warn("CultBridge catalog export failed: {}", ex.toString());
                this.catalog = Catalog.Result.EMPTY;
            }
            this.ready = true;
        }, "CultBridge-catalog");
        t.setDaemon(true);
        t.start();
    }

    public void onServerStopping() {
        if (client != null) {
            client.flushAndSignal(false, 2_000);
        }
    }

    public void onServerStopped() {
        if (client != null) {
            client.flushAndSignal(true, 2_000);
        }
        server = null;
    }

    public CommandGate gate() {
        return gate;
    }

    public boolean forceSave() {
        return forceSave;
    }

    public boolean isTestMode() {
        return testMode;
    }

    public void setGate(CommandGate gate) {
        this.gate = gate;
    }

    public void setForceSave(boolean forceSave) {
        this.forceSave = forceSave;
    }

    /** Called on the server thread when a player's data file was written. */
    public void onPlayerSaved(UUID player) {
        Set<String> keys = pendingDurable.remove(player);
        if (keys == null || keys.isEmpty()) {
            return;
        }
        for (String key : keys) {
            if (client != null) {
                client.markDurable(key);
            }
        }
    }

    public void addPendingDurable(UUID player, String key) {
        pendingDurable.computeIfAbsent(player, k -> new LinkedHashSet<>()).add(key);
    }

    public boolean isPendingDurable(UUID player, String key) {
        Set<String> keys = pendingDurable.get(player);
        return keys != null && keys.contains(key);
    }

    /** Deliver an encoded result frame (bridge in production, sink in tests). */
    public void deliver(String frame) {
        Consumer<String> sink = resultSink;
        if (sink != null) {
            sink.accept(frame);
        }
        if (client != null) {
            client.sendLater(frame);
        }
    }

    public void deliverLazy(java.util.function.Supplier<String> encoder) {
        Consumer<String> sink = resultSink;
        if (sink != null) {
            sink.accept(encoder.get());
            return;
        }
        if (client != null) {
            client.sendLater(encoder);
        }
    }

    public void setResultSink(Consumer<String> sink) {
        this.resultSink = sink;
    }

    // ---------------------------------------------------------------------------------------
    // Bridge-thread side (BridgeClient.Host)
    // ---------------------------------------------------------------------------------------

    @Override
    public JsonObject helloInfo() {
        JsonObject o = new JsonObject();
        MinecraftServer srv = server;
        o.addProperty("world_id", worldId);
        long gameTime = 0;
        String difficulty = "normal";
        boolean hardcore = false;
        if (srv != null) {
            try {
                gameTime = srv.overworld().getGameTime();
                difficulty = srv.getWorldData().getDifficulty().getKey();
                hardcore = srv.isHardcore();
            } catch (RuntimeException ignored) {
                // values stay at defaults
            }
        }
        o.addProperty("game_time", gameTime);
        o.addProperty("mod_version", CultBridge.VERSION);
        o.addProperty("forge", ForgeVersion.getVersion());
        o.addProperty("mc", "1.20.1");
        o.addProperty("difficulty", difficulty);
        o.addProperty("hardcore", hardcore);
        JsonObject hashes = new JsonObject();
        Catalog.Result cat = catalog;
        if (cat != null) {
            hashes.addProperty("items", cat.itemsHash());
            hashes.addProperty("recipes", cat.recipesHash());
        }
        o.add("catalog_hashes", hashes);
        JsonArray caps = new JsonArray();
        CAPS.forEach(caps::add);
        o.add("caps", caps);
        JsonArray onlineArr = new JsonArray();
        for (String uuid : online) {
            if (onlineArr.size() >= 1000) {
                break;
            }
            onlineArr.add(uuid);
        }
        o.add("online", onlineArr);
        return o;
    }

    @Override
    public void onWelcome(JsonObject config) {
        JsonElement subs = config.get("subscriptions");
        if (subs != null && subs.isJsonArray()) {
            Set<String> set = new HashSet<>();
            for (JsonElement el : subs.getAsJsonArray()) {
                if (el.isJsonPrimitive()) {
                    set.add(el.getAsString());
                }
            }
            queue.setSubscriptions(set);
        }
        List<String> allow = new ArrayList<>();
        JsonElement al = config.get("command_allowlist");
        if (al != null && al.isJsonArray()) {
            for (JsonElement el : al.getAsJsonArray()) {
                if (el.isJsonPrimitive()) {
                    allow.add(el.getAsString());
                }
            }
        } else {
            allow.addAll(CommandGate.DEFAULT_ALLOWLIST);
        }
        int level = (int) FrameCodec.num(config, "command_permission_level", CommandGate.MAX_PERMISSION_LEVEL);
        gate = new CommandGate(allow, level);
        forceSave = FrameCodec.bool(config, "force_player_save", true);
    }

    @Override
    public void onAction(JsonObject frame) {
        Actions.submit(this, frame);
    }

    @Override
    public void onQuery(JsonObject frame) {
        Queries.submit(this, frame);
    }

    @Override
    public List<String> catalogFrames(boolean items, boolean recipes) {
        Catalog.Result cat = catalog;
        if (cat == null) {
            return Collections.emptyList();
        }
        List<String> out = new ArrayList<>();
        if (items) {
            out.addAll(cat.itemFrames());
        }
        if (recipes) {
            out.addAll(cat.recipeFrames());
        }
        return out;
    }

    @Override
    public boolean serverReady() {
        return ready && server != null;
    }

}
