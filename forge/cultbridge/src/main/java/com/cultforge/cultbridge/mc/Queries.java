package com.cultforge.cultbridge.mc;

import com.cultforge.cultbridge.core.FrameCodec;
import com.google.gson.JsonElement;
import com.google.gson.JsonObject;
import net.minecraft.advancements.Advancement;
import net.minecraft.core.registries.BuiltInRegistries;
import net.minecraft.resources.ResourceLocation;
import net.minecraft.server.MinecraftServer;
import net.minecraft.server.level.ServerPlayer;
import net.minecraft.stats.ServerStatsCounter;
import net.minecraft.stats.StatType;
import net.minecraft.stats.Stats;
import net.minecraft.world.item.ItemStack;
import net.minecraft.core.Registry;
import net.minecraftforge.registries.ForgeRegistries;

import java.util.ArrayList;
import java.util.LinkedHashMap;
import java.util.List;
import java.util.Map;
import java.util.UUID;

/**
 * Read-only queries. Copies are taken on the server thread into plain Java maps/lists;
 * JSON serialisation happens later on the bridge thread.
 */
public final class Queries {
    private Queries() {
    }

    public static void submit(BridgeRuntime rt, JsonObject frame) {
        String id = FrameCodec.str(frame, "id", null);
        if (id == null || id.length() > 64) {
            return;
        }
        String kind = FrameCodec.str(frame, "kind", "");
        JsonElement p = frame.get("params");
        JsonObject params = p != null && p.isJsonObject() ? p.getAsJsonObject() : new JsonObject();
        MinecraftServer server = rt.server();
        if (server == null) {
            rt.deliver(FrameCodec.queryResult(id, false, Map.of("error", "server_not_ready")));
            return;
        }
        server.execute(() -> {
            Object data;
            boolean ok = true;
            try {
                data = switch (kind) {
                    case "player_snapshot" -> playerSnapshot(server, FrameCodec.str(params, "player", ""));
                    case "online_players" -> onlinePlayers(server);
                    case "marker_check" -> markerCheck(server, params);
                    default -> null;
                };
            } catch (RuntimeException ex) {
                data = Map.of("error", "internal");
                ok = false;
            }
            if (data == null) {
                data = Map.of("error", "unknown_query_or_player");
                ok = false;
            }
            Object result = data;
            boolean success = ok;
            rt.deliverLazy(() -> FrameCodec.queryResult(id, success, result));
        });
    }

    private static ServerPlayer player(MinecraftServer server, String uuid) {
        try {
            return server.getPlayerList().getPlayer(UUID.fromString(uuid));
        } catch (RuntimeException ex) {
            return null;
        }
    }

    static Map<String, Object> onlinePlayers(MinecraftServer server) {
        List<Map<String, Object>> rows = new ArrayList<>();
        for (ServerPlayer p : server.getPlayerList().getPlayers()) {
            Map<String, Object> row = new LinkedHashMap<>();
            row.put("uuid", p.getStringUUID());
            row.put("name", p.getGameProfile().getName());
            row.put("gm", p.gameMode.getGameModeForPlayer().getName());
            row.put("dim", p.level().dimension().location().toString());
            rows.add(row);
        }
        return Map.of("players", rows);
    }

    static Map<String, Object> markerCheck(MinecraftServer server, JsonObject params) {
        ServerPlayer p = player(server, FrameCodec.str(params, "player", ""));
        if (p == null) {
            return null;
        }
        List<String> present = new ArrayList<>();
        List<String> missing = new ArrayList<>();
        JsonElement keys = params.get("keys");
        if (keys != null && keys.isJsonArray()) {
            for (JsonElement k : keys.getAsJsonArray()) {
                String key = k.getAsString();
                (Markers.has(p, key) ? present : missing).add(key);
            }
        }
        return Map.of("present", present, "missing", missing);
    }

    private static List<Map<String, Object>> stacks(Iterable<ItemStack> items) {
        List<Map<String, Object>> out = new ArrayList<>();
        for (ItemStack s : items) {
            if (s.isEmpty()) {
                continue;
            }
            Map<String, Object> m = new LinkedHashMap<>();
            m.put("item", String.valueOf(ForgeRegistries.ITEMS.getKey(s.getItem())));
            m.put("count", s.getCount());
            out.add(m);
        }
        return out;
    }

    static Map<String, Object> playerSnapshot(MinecraftServer server, String uuid) {
        ServerPlayer p = player(server, uuid);
        if (p == null) {
            return null;
        }
        Map<String, Object> out = new LinkedHashMap<>();
        out.put("inventory", stacks(p.getInventory().items));
        out.put("armor", stacks(p.getInventory().armor));
        out.put("offhand", stacks(p.getInventory().offhand));
        List<ItemStack> ender = new ArrayList<>();
        for (int i = 0; i < p.getEnderChestInventory().getContainerSize(); i++) {
            ender.add(p.getEnderChestInventory().getItem(i));
        }
        out.put("ender_chest", stacks(ender));
        ServerStatsCounter stats = p.getStats();
        Map<String, Object> st = new LinkedHashMap<>();
        st.put("mined", statMap(stats, Stats.BLOCK_MINED, BuiltInRegistries.BLOCK));
        st.put("picked_up", statMap(stats, Stats.ITEM_PICKED_UP, BuiltInRegistries.ITEM));
        st.put("crafted", statMap(stats, Stats.ITEM_CRAFTED, BuiltInRegistries.ITEM));
        st.put("killed", statMap(stats, Stats.ENTITY_KILLED, BuiltInRegistries.ENTITY_TYPE));
        st.put("custom", statMap(stats, Stats.CUSTOM, BuiltInRegistries.CUSTOM_STAT));
        out.put("stats", st);
        List<String> adv = new ArrayList<>();
        for (Advancement a : server.getAdvancements().getAllAdvancements()) {
            String id = a.getId().toString();
            if (id.contains(":recipes/")) {
                continue;
            }
            if (p.getAdvancements().getOrStartProgress(a).isDone()) {
                adv.add(id);
            }
        }
        out.put("advancements", adv);
        out.put("pos", List.of(p.getX(), p.getY(), p.getZ()));
        out.put("dim", p.level().dimension().location().toString());
        out.put("gm", p.gameMode.getGameModeForPlayer().getName());
        out.put("xp_level", p.experienceLevel);
        return out;
    }

    private static <T> Map<String, Integer> statMap(ServerStatsCounter counter, StatType<T> type, Registry<T> registry) {
        Map<String, Integer> out = new LinkedHashMap<>();
        for (T value : registry) {
            if (!type.contains(value)) {
                continue; // nobody ever incremented it: avoid creating Stat objects
            }
            int v = counter.getValue(type.get(value));
            if (v != 0) {
                ResourceLocation key = registry.getKey(value);
                out.put(String.valueOf(key), v);
            }
        }
        return out;
    }
}
