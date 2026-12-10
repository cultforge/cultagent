package com.cultforge.cultbridge.mc;

import com.cultforge.cultbridge.core.CommandGate;
import com.cultforge.cultbridge.core.FrameCodec;
import com.google.gson.JsonArray;
import com.google.gson.JsonElement;
import com.google.gson.JsonObject;
import com.mojang.logging.LogUtils;
import net.minecraft.commands.CommandSourceStack;
import net.minecraft.core.BlockPos;
import net.minecraft.core.registries.Registries;
import net.minecraft.network.chat.Component;
import net.minecraft.resources.ResourceKey;
import net.minecraft.resources.ResourceLocation;
import net.minecraft.server.MinecraftServer;
import net.minecraft.server.level.ServerLevel;
import net.minecraft.server.level.ServerPlayer;
import net.minecraft.world.entity.item.ItemEntity;
import net.minecraft.world.entity.player.Inventory;
import net.minecraft.world.item.Item;
import net.minecraft.world.item.ItemStack;
import net.minecraft.world.item.Items;
import net.minecraft.world.level.Level;
import net.minecraft.world.phys.Vec2;
import net.minecraft.world.phys.Vec3;
import net.minecraftforge.registries.ForgeRegistries;
import org.slf4j.Logger;

import java.util.ArrayList;
import java.util.LinkedHashMap;
import java.util.List;
import java.util.Map;
import java.util.Set;
import java.util.UUID;

/**
 * Typed actions. {@link #submit} runs on the bridge thread (light validation) and schedules
 * {@link #apply} on the server thread via {@code server.execute}. Player-affecting actions are
 * idempotent through {@link Markers}.
 */
public final class Actions {
    private static final Logger LOG = LogUtils.getLogger();
    public static final Set<String> KINDS = Set.of(
            "give_items", "remove_items", "message", "add_xp", "set_xp_level", "teleport", "run_command");
    public static final String SRC_TAG = "cultbridge:src";
    private static final int MAX_ITEM_COUNT = 2304; // 36 slots x 64

    private Actions() {
    }

    /** Outcome of one action, encoded as an action_result frame. */
    public static final class Result {
        public final String status;
        public final boolean retryable;
        public final String code;
        public final boolean durable;
        public final Map<String, Object> detail;

        Result(String status, boolean retryable, String code, boolean durable, Map<String, Object> detail) {
            this.status = status;
            this.retryable = retryable;
            this.code = code;
            this.durable = durable;
            this.detail = detail == null ? new LinkedHashMap<>() : detail;
        }

        static Result applied(boolean durable, Map<String, Object> detail) {
            return new Result("applied", false, null, durable, detail);
        }

        static Result already(boolean durable) {
            return new Result("already_applied", false, null, durable, null);
        }

        static Result deferred(String code) {
            return new Result("deferred", true, code, false, null);
        }

        static Result failed(String code, boolean retryable) {
            return new Result("failed", retryable, code, false, null);
        }

        static Result failed(String code, boolean retryable, Map<String, Object> detail) {
            return new Result("failed", retryable, code, false, detail);
        }

        public String encode(String key) {
            return FrameCodec.actionResult(key, status, retryable, code, durable, detail);
        }
    }

    // --- bridge thread ----------------------------------------------------------------------

    public static void submit(BridgeRuntime rt, JsonObject frame) {
        String key = FrameCodec.str(frame, "key", null);
        if (key == null || key.isEmpty() || key.length() > 128) {
            LOG.warn("CultBridge: action without a valid key ignored");
            return;
        }
        String kind = FrameCodec.str(frame, "kind", "");
        String player = FrameCodec.str(frame, "player", null);
        JsonElement p = frame.get("params");
        JsonObject params = p != null && p.isJsonObject() ? p.getAsJsonObject() : new JsonObject();
        if (!KINDS.contains(kind)) {
            rt.deliver(Result.failed("unknown_kind", false).encode(key));
            return;
        }
        MinecraftServer server = rt.server();
        if (server == null) {
            rt.deliver(Result.failed("server_not_ready", true).encode(key));
            return;
        }
        server.execute(() -> {
            Result r;
            try {
                r = apply(rt, server, key, kind, player, params);
            } catch (RuntimeException ex) {
                LOG.warn("CultBridge action {} failed: {}", kind, ex.toString());
                r = Result.failed("internal", true);
            }
            Result result = r;
            rt.deliverLazy(() -> result.encode(key));
        });
    }

    // --- server thread ----------------------------------------------------------------------

    public static Result apply(BridgeRuntime rt, MinecraftServer server, String key, String kind, String player,
                               JsonObject params) {
        if (!server.isSameThread()) {
            return Result.failed("internal", true, detail("reason", "not_on_server_thread"));
        }
        return switch (kind) {
            case "give_items" -> giveItems(rt, server, key, player, params);
            case "remove_items" -> removeItems(rt, server, key, player, params);
            case "message" -> message(server, player, params);
            case "add_xp" -> addXp(rt, server, key, player, params);
            case "set_xp_level" -> setXpLevel(rt, server, key, player, params);
            case "teleport" -> teleport(server, player, params);
            case "run_command" -> runCommand(rt, server, key, player, params);
            default -> Result.failed("unknown_kind", false);
        };
    }

    private static ServerPlayer online(MinecraftServer server, String uuid) {
        if (uuid == null) {
            return null;
        }
        try {
            return server.getPlayerList().getPlayer(UUID.fromString(uuid));
        } catch (IllegalArgumentException ex) {
            return null;
        }
    }

    private static boolean isUuid(String s) {
        try {
            UUID.fromString(s);
            return true;
        } catch (RuntimeException ex) {
            return false;
        }
    }

    /** Marks the key applied for this player and returns whether it is already on disk. */
    private static boolean markApplied(BridgeRuntime rt, MinecraftServer server, ServerPlayer p, String key) {
        Markers.put(p, key, System.currentTimeMillis());
        rt.addPendingDurable(p.getUUID(), key);
        if (rt.forceSave()) {
            PlayerSaver.save(server, p); // fires PlayerEvent.SaveToFile -> durable
        }
        return !rt.isPendingDurable(p.getUUID(), key);
    }

    private static Result alreadyApplied(BridgeRuntime rt, ServerPlayer p, String key) {
        return Result.already(!rt.isPendingDurable(p.getUUID(), key));
    }

    // give_items ---------------------------------------------------------------------------

    static final class ParsedItems {
        final List<ItemStack> stacks = new ArrayList<>();
        String error;
    }

    static ParsedItems parseItems(JsonObject params) {
        ParsedItems out = new ParsedItems();
        JsonElement el = params.get("items");
        if (el == null || !el.isJsonArray() || el.getAsJsonArray().isEmpty() || el.getAsJsonArray().size() > 16) {
            out.error = "bad_params";
            return out;
        }
        for (JsonElement e : el.getAsJsonArray()) {
            if (!e.isJsonObject()) {
                out.error = "bad_params";
                return out;
            }
            JsonObject o = e.getAsJsonObject();
            String id = FrameCodec.str(o, "item", "");
            long count = FrameCodec.num(o, "count", 0);
            ResourceLocation rl = ResourceLocation.tryParse(id);
            if (rl == null || !ForgeRegistries.ITEMS.containsKey(rl)) {
                out.error = "unknown_item";
                return out;
            }
            Item item = ForgeRegistries.ITEMS.getValue(rl);
            if (item == null || item == Items.AIR) {
                out.error = "unknown_item";
                return out;
            }
            if (count < 1 || count > MAX_ITEM_COUNT) {
                out.error = "bad_params";
                return out;
            }
            int max = Math.max(1, new ItemStack(item).getMaxStackSize());
            long left = count;
            while (left > 0) {
                int n = (int) Math.min(max, left);
                out.stacks.add(new ItemStack(item, n));
                left -= n;
            }
        }
        return out;
    }

    /** Simulates insertion into a copy of the 36 main slots. */
    public static boolean canFit(List<ItemStack> mainSlots, List<ItemStack> toInsert) {
        List<ItemStack> slots = new ArrayList<>(mainSlots.size());
        for (ItemStack s : mainSlots) {
            slots.add(s.copy());
        }
        for (ItemStack in : toInsert) {
            int left = in.getCount();
            for (ItemStack s : slots) {
                if (left == 0) {
                    break;
                }
                if (!s.isEmpty() && ItemStack.isSameItemSameTags(s, in) && s.isStackable()) {
                    int room = Math.min(s.getMaxStackSize(), 64) - s.getCount();
                    if (room > 0) {
                        int moved = Math.min(room, left);
                        s.grow(moved);
                        left -= moved;
                    }
                }
            }
            for (int i = 0; i < slots.size() && left > 0; i++) {
                if (slots.get(i).isEmpty()) {
                    int moved = Math.min(in.getMaxStackSize(), left);
                    slots.set(i, in.copyWithCount(moved));
                    left -= moved;
                }
            }
            if (left > 0) {
                return false;
            }
        }
        return true;
    }

    private static Result giveItems(BridgeRuntime rt, MinecraftServer server, String key, String uuid,
                                    JsonObject params) {
        ParsedItems parsed = parseItems(params);
        if (parsed.error != null) {
            return Result.failed(parsed.error, false);
        }
        String onFull = FrameCodec.str(params, "on_full", "defer");
        if (!onFull.equals("defer") && !onFull.equals("drop") && !onFull.equals("fail")) {
            return Result.failed("bad_params", false);
        }
        ServerPlayer p = online(server, uuid);
        if (p == null) {
            return uuid != null && isUuid(uuid) ? Result.deferred("player_offline") : Result.failed("bad_params", false);
        }
        if (Markers.has(p, key)) {
            return alreadyApplied(rt, p, key);
        }
        Inventory inv = p.getInventory();
        boolean fits = canFit(inv.items, parsed.stacks);
        if (!fits && !onFull.equals("drop")) {
            // Non-atomic "defer" behaves atomically: a partial delivery could not be resumed safely.
            return onFull.equals("fail")
                    ? Result.failed("inventory_full", false)
                    : Result.deferred("inventory_full");
        }
        List<Map<String, Object>> inserted = new ArrayList<>();
        List<Map<String, Object>> overflow = new ArrayList<>();
        for (ItemStack stack : parsed.stacks) {
            ItemStack s = stack.copy();
            int before = s.getCount();
            inv.add(s);
            int added = before - s.getCount();
            String id = String.valueOf(ForgeRegistries.ITEMS.getKey(stack.getItem()));
            if (added > 0) {
                inserted.add(itemMap(id, added));
            }
            if (!s.isEmpty()) {
                overflow.add(itemMap(id, s.getCount()));
                dropTagged(p, s, "reward");
            }
        }
        inv.setChanged();
        boolean durable = markApplied(rt, server, p, key);
        Map<String, Object> d = detail("inserted", inserted, "overflow", overflow,
                "policy_applied", overflow.isEmpty() ? "none" : "drop");
        return Result.applied(durable, d);
    }

    static void dropTagged(ServerPlayer p, ItemStack stack, String source) {
        Level level = p.level();
        ItemEntity e = new ItemEntity(level, p.getX(), p.getY(), p.getZ(), stack);
        e.getPersistentData().putString(SRC_TAG, source);
        e.setPickUpDelay(10);
        level.addFreshEntity(e);
    }

    private static Map<String, Object> itemMap(String id, int count) {
        Map<String, Object> m = new LinkedHashMap<>();
        m.put("item", id);
        m.put("count", count);
        return m;
    }

    // remove_items -------------------------------------------------------------------------

    private static Result removeItems(BridgeRuntime rt, MinecraftServer server, String key, String uuid,
                                      JsonObject params) {
        ParsedItems parsed = parseItems(params);
        if (parsed.error != null) {
            return Result.failed(parsed.error, false);
        }
        ServerPlayer p = online(server, uuid);
        if (p == null) {
            return Result.deferred("player_offline");
        }
        if (Markers.has(p, key)) {
            return alreadyApplied(rt, p, key);
        }
        boolean exact = FrameCodec.bool(params, "exact", false);
        Map<Item, Integer> wanted = new LinkedHashMap<>();
        for (ItemStack s : parsed.stacks) {
            wanted.merge(s.getItem(), s.getCount(), Integer::sum);
        }
        Inventory inv = p.getInventory();
        if (exact) {
            for (Map.Entry<Item, Integer> e : wanted.entrySet()) {
                if (inv.countItem(e.getKey()) < e.getValue()) {
                    return Result.failed("insufficient_items", false);
                }
            }
        }
        List<Map<String, Object>> removed = new ArrayList<>();
        for (Map.Entry<Item, Integer> e : wanted.entrySet()) {
            Item item = e.getKey();
            int n = inv.clearOrCountMatchingItems(s -> s.is(item), e.getValue(), p.inventoryMenu.getCraftSlots());
            removed.add(itemMap(String.valueOf(ForgeRegistries.ITEMS.getKey(item)), n));
        }
        inv.setChanged();
        boolean durable = markApplied(rt, server, p, key);
        return Result.applied(durable, detail("removed", removed));
    }

    // message / xp / teleport --------------------------------------------------------------

    private static Result message(MinecraftServer server, String uuid, JsonObject params) {
        String text = FrameCodec.str(params, "text", "");
        String to = FrameCodec.str(params, "to", "player");
        if (text.isEmpty() || text.length() > 256) {
            return Result.failed("bad_params", false);
        }
        Component c = Component.literal(text); // never parsed as JSON: no click-event injection
        if ("all".equals(to)) {
            server.getPlayerList().broadcastSystemMessage(c, false);
            return Result.applied(true, null);
        }
        ServerPlayer p = online(server, uuid);
        if (p == null) {
            return Result.deferred("player_offline");
        }
        p.sendSystemMessage(c);
        return Result.applied(true, null);
    }

    private static Result addXp(BridgeRuntime rt, MinecraftServer server, String key, String uuid, JsonObject params) {
        long levels = FrameCodec.num(params, "levels", 0);
        long points = FrameCodec.num(params, "points", 0);
        if ((levels == 0) == (points == 0) || Math.abs(levels) > 1000 || Math.abs(points) > 1_000_000) {
            return Result.failed("bad_params", false);
        }
        ServerPlayer p = online(server, uuid);
        if (p == null) {
            return Result.deferred("player_offline");
        }
        if (Markers.has(p, key)) {
            return alreadyApplied(rt, p, key);
        }
        if (levels != 0) {
            p.giveExperienceLevels((int) levels);
        } else {
            p.giveExperiencePoints((int) points);
        }
        boolean durable = markApplied(rt, server, p, key);
        return Result.applied(durable, detail("level", p.experienceLevel));
    }

    private static Result setXpLevel(BridgeRuntime rt, MinecraftServer server, String key, String uuid,
                                     JsonObject params) {
        long level = FrameCodec.num(params, "level", -1);
        if (level < 0 || level > 10_000) {
            return Result.failed("bad_params", false);
        }
        ServerPlayer p = online(server, uuid);
        if (p == null) {
            return Result.deferred("player_offline");
        }
        if (Markers.has(p, key)) {
            return alreadyApplied(rt, p, key);
        }
        p.setExperienceLevels((int) level);
        boolean durable = markApplied(rt, server, p, key);
        return Result.applied(durable, detail("level", p.experienceLevel));
    }

    private static Result teleport(MinecraftServer server, String uuid, JsonObject params) {
        ResourceLocation dim = ResourceLocation.tryParse(FrameCodec.str(params, "dim", "minecraft:overworld"));
        if (dim == null || !params.has("x") || !params.has("y") || !params.has("z")) {
            return Result.failed("bad_params", false);
        }
        double x = params.get("x").getAsDouble();
        double y = params.get("y").getAsDouble();
        double z = params.get("z").getAsDouble();
        ServerLevel level = server.getLevel(ResourceKey.create(Registries.DIMENSION, dim));
        if (level == null || Math.abs(x) > 29_999_000 || Math.abs(z) > 29_999_000) {
            return Result.failed("unsafe_destination", false);
        }
        if (y < level.getMinBuildHeight() || y > level.getMaxBuildHeight()) {
            return Result.failed("unsafe_destination", false);
        }
        BlockPos pos = BlockPos.containing(x, y, z);
        if (!level.hasChunkAt(pos)) {
            return Result.failed("unsafe_destination", true, detail("reason", "chunk_not_loaded"));
        }
        ServerPlayer p = online(server, uuid);
        if (p == null) {
            return Result.deferred("player_offline");
        }
        List<Object> from = List.of(p.getX(), p.getY(), p.getZ(), p.level().dimension().location().toString());
        p.teleportTo(level, x, y, z, p.getYRot(), p.getXRot());
        return Result.applied(true, detail("from", from, "to", List.of(x, y, z, dim.toString())));
    }

    // run_command --------------------------------------------------------------------------

    private static Result runCommand(BridgeRuntime rt, MinecraftServer server, String key, String uuid,
                                     JsonObject params) {
        String command = FrameCodec.str(params, "command", "");
        CommandGate gate = rt.gate();
        String denied = gate.check(command);
        if (denied != null) {
            return Result.failed(denied, false);
        }
        ServerPlayer p = null;
        if (uuid != null) {
            p = online(server, uuid);
            if (p == null) {
                return Result.deferred("player_offline");
            }
            if (Markers.has(p, key)) {
                return alreadyApplied(rt, p, key);
            }
        } else if (WorldData.get(server).hasMarker(key)) {
            return Result.already(true);
        }
        CapturingSource capture = new CapturingSource();
        ServerLevel overworld = server.overworld();
        CommandSourceStack src = new CommandSourceStack(capture, Vec3.atLowerCornerOf(overworld.getSharedSpawnPos()),
                Vec2.ZERO, overworld, gate.permissionLevel(), "CultBridge", Component.literal("CultBridge"),
                server, null);
        int successCount = server.getCommands().performPrefixedCommand(src, CommandGate.bare(command));
        Map<String, Object> d = detail("success_count", successCount, "output", capture.lines());
        if (successCount <= 0) {
            return Result.failed("command_failed", false, d);
        }
        if (p != null) {
            return Result.applied(markApplied(rt, server, p, key), d);
        }
        WorldData.get(server).putMarker(key, System.currentTimeMillis());
        return Result.applied(true, d);
    }

    static Map<String, Object> detail(Object... kv) {
        Map<String, Object> m = new LinkedHashMap<>();
        for (int i = 0; i + 1 < kv.length; i += 2) {
            m.put((String) kv[i], kv[i + 1]);
        }
        return m;
    }

    /** For tests: build a params object. */
    public static JsonObject giveParams(String onFull, String... itemCountPairs) {
        JsonObject o = new JsonObject();
        JsonArray arr = new JsonArray();
        for (int i = 0; i + 1 < itemCountPairs.length; i += 2) {
            JsonObject it = new JsonObject();
            it.addProperty("item", itemCountPairs[i]);
            it.addProperty("count", Integer.parseInt(itemCountPairs[i + 1]));
            arr.add(it);
        }
        o.add("items", arr);
        o.addProperty("atomic", true);
        o.addProperty("on_full", onFull);
        return o;
    }
}
