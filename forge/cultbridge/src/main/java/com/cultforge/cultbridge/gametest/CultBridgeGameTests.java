package com.cultforge.cultbridge.gametest;

import com.cultforge.cultbridge.CultBridge;
import com.cultforge.cultbridge.core.CommandGate;
import com.cultforge.cultbridge.core.EventRecord;
import com.cultforge.cultbridge.core.FrameCodec;
import com.cultforge.cultbridge.mc.Actions;
import com.cultforge.cultbridge.mc.BridgeRuntime;
import com.cultforge.cultbridge.mc.Markers;
import com.google.gson.JsonObject;
import com.mojang.authlib.GameProfile;
import io.netty.channel.embedded.EmbeddedChannel;
import net.minecraft.gametest.framework.GameTest;
import net.minecraft.gametest.framework.GameTestHelper;
import net.minecraft.network.Connection;
import net.minecraft.network.protocol.PacketFlow;
import net.minecraft.server.MinecraftServer;
import net.minecraft.server.level.ServerLevel;
import net.minecraft.server.level.ServerPlayer;
import net.minecraft.world.entity.item.ItemEntity;
import net.minecraft.world.item.ItemStack;
import net.minecraft.world.item.Items;
import net.minecraftforge.common.ForgeHooks;
import net.minecraftforge.gametest.GameTestHolder;
import net.minecraftforge.gametest.PrefixGameTestTemplate;

import java.util.List;
import java.util.Map;
import java.util.UUID;
import java.util.concurrent.ConcurrentHashMap;

/**
 * Headless GameTests (run with the gameTestServer run config; the mod is in test mode via the
 * {@code cultbridge.gametest} system property, so events are captured instead of sent).
 */
@GameTestHolder(CultBridge.MODID)
@PrefixGameTestTemplate(false)
public final class CultBridgeGameTests {
    private static final String TEMPLATE = "empty";
    private static final Map<String, JsonObject> RESULTS = new ConcurrentHashMap<>();
    private static final String[] STONE_TOOLS = {
        "minecraft:stone_pickaxe", "1", "minecraft:stone_axe", "1", "minecraft:stone_sword", "1",
        "minecraft:stone_shovel", "1", "minecraft:stone_hoe", "1"};

    private CultBridgeGameTests() {
    }

    private static BridgeRuntime runtime(GameTestHelper helper) {
        BridgeRuntime rt = BridgeRuntime.get();
        if (rt == null || !rt.isTestMode()) {
            helper.fail("cultbridge is not in test mode (set -Dcultbridge.gametest=true)");
        }
        rt.ensureServer(helper.getLevel().getServer());
        rt.setResultSink(frame -> {
            JsonObject o = FrameCodec.parse(frame);
            String key = FrameCodec.str(o, "key", null);
            if (key != null) {
                RESULTS.put(key, o);
            }
        });
        return rt;
    }

    /**
     * 1.20.1's GameTestHelper.makeMockServerPlayerInLevel() crashes (Connection without a channel:
     * NPE in placeNewPlayer). Same approach as later versions: back the connection with an
     * EmbeddedChannel.
     */
    private static ServerPlayer mockPlayer(GameTestHelper helper) {
        MinecraftServer server = helper.getLevel().getServer();
        String name = "cb" + UUID.randomUUID().toString().substring(0, 8);
        ServerPlayer p = new ServerPlayer(server, helper.getLevel(), new GameProfile(UUID.randomUUID(), name));
        Connection connection = new Connection(PacketFlow.SERVERBOUND);
        new EmbeddedChannel(connection);
        server.getPlayerList().placeNewPlayer(connection, p);
        return p;
    }

    private static List<EventRecord> eventsFor(BridgeRuntime rt, ServerPlayer p, String type) {
        String uuid = p.getStringUUID();
        return rt.captured.stream().filter(r -> uuid.equals(r.uuid) && type.equals(r.type)).toList();
    }

    private static void done(GameTestHelper helper, ServerPlayer p) {
        helper.getLevel().getServer().getPlayerList().remove(p);
        helper.succeed();
    }

    private static String key() {
        return "ex_gt_" + UUID.randomUUID().toString().replace("-", "").substring(0, 16) + ":0";
    }

    /** S-b: pickup reports the amount actually picked up (partial pickup when nearly full). */
    @GameTest(template = TEMPLATE, templateNamespace = CultBridge.MODID)
    public static void pickupEmitsPickedUpCount(GameTestHelper helper) {
        BridgeRuntime rt = runtime(helper);
        ServerPlayer p = mockPlayer(helper);
        ServerLevel level = helper.getLevel();
        ItemEntity full = new ItemEntity(level, p.getX(), p.getY(), p.getZ(), new ItemStack(Items.COBBLESTONE, 12));
        full.setNoPickUpDelay();
        level.addFreshEntity(full);
        full.playerTouch(p);
        // Nearly full inventory: only 7 more cobblestone fit.
        for (int i = 0; i < 36; i++) {
            p.getInventory().items.set(i, new ItemStack(Items.STONE, 64));
        }
        p.getInventory().items.set(35, new ItemStack(Items.COBBLESTONE, 57));
        ItemEntity partial = new ItemEntity(level, p.getX(), p.getY(), p.getZ(), new ItemStack(Items.COBBLESTONE, 12));
        partial.setNoPickUpDelay();
        level.addFreshEntity(partial);
        partial.playerTouch(p);
        // Partial pickups are reported at the end of the tick (see ForgeEvents.onServerTick).
        helper.succeedWhen(() -> {
            List<EventRecord> ev = eventsFor(rt, p, "item_collected");
            helper.assertTrue(ev.size() == 2, "expected 2 pickup events, got " + ev);
            helper.assertTrue(ev.get(0).count() == 12 && "world".equals(ev.get(0).data.get("source")),
                    "first pickup should be 12 world: " + ev.get(0));
            helper.assertTrue(ev.get(1).count() == 7, "partial pickup should report 7: " + ev.get(1));
            helper.assertTrue(partial.getItem().getCount() == 5, "5 cobblestone should stay on the ground");
            partial.discard();
            helper.getLevel().getServer().getPlayerList().remove(p);
        });
    }

    @GameTest(template = TEMPLATE, templateNamespace = CultBridge.MODID)
    public static void tossedItemsAreNotWorldPickups(GameTestHelper helper) {
        BridgeRuntime rt = runtime(helper);
        ServerPlayer p = mockPlayer(helper);
        ItemEntity tossed = ForgeHooks.onPlayerTossEvent(p, new ItemStack(Items.DIRT, 3), false);
        helper.assertTrue(tossed != null, "toss produced no entity");
        helper.assertTrue("player_drop".equals(tossed.getPersistentData().getString(Actions.SRC_TAG)),
                "tossed entity not tagged");
        tossed.setNoPickUpDelay();
        tossed.playerTouch(p);
        List<EventRecord> picked = eventsFor(rt, p, "item_collected");
        helper.assertTrue(picked.size() == 1 && "player_drop".equals(picked.get(0).data.get("source")),
                "re-picked toss must report source=player_drop: " + picked);
        List<EventRecord> dropped = eventsFor(rt, p, "item_dropped");
        helper.assertTrue(dropped.size() == 1 && dropped.get(0).count() == 3, "item_dropped missing: " + dropped);
        done(helper, p);
    }

    @GameTest(template = TEMPLATE, templateNamespace = CultBridge.MODID)
    public static void giveItemsIsAtomicWhenInventoryFull(GameTestHelper helper) {
        BridgeRuntime rt = runtime(helper);
        MinecraftServer server = helper.getLevel().getServer();
        ServerPlayer p = mockPlayer(helper);
        for (int i = 0; i < 36; i++) {
            p.getInventory().items.set(i, new ItemStack(Items.STONE, 64));
        }
        String key = key();
        Actions.Result fail = Actions.apply(rt, server, key, "give_items", p.getStringUUID(),
                Actions.giveParams("fail", STONE_TOOLS));
        helper.assertTrue("failed".equals(fail.status) && "inventory_full".equals(fail.code),
                "on_full=fail should fail: " + fail.status + "/" + fail.code);
        Actions.Result defer = Actions.apply(rt, server, key, "give_items", p.getStringUUID(),
                Actions.giveParams("defer", STONE_TOOLS));
        helper.assertTrue("deferred".equals(defer.status) && "inventory_full".equals(defer.code),
                "on_full=defer should defer: " + defer.status + "/" + defer.code);
        helper.assertTrue(p.getInventory().countItem(Items.STONE_PICKAXE) == 0, "partial delivery happened");
        helper.assertTrue(!Markers.has(p, key), "marker written without delivery");
        // Free exactly 5 slots: now the whole bundle fits and is delivered at once.
        for (int i = 0; i < 5; i++) {
            p.getInventory().items.set(i, ItemStack.EMPTY);
        }
        Actions.Result ok = Actions.apply(rt, server, key, "give_items", p.getStringUUID(),
                Actions.giveParams("defer", STONE_TOOLS));
        helper.assertTrue("applied".equals(ok.status), "bundle should apply after freeing space: " + ok.status);
        helper.assertTrue(p.getInventory().countItem(Items.STONE_HOE) == 1, "stone hoe missing");
        done(helper, p);
    }

    @GameTest(template = TEMPLATE, templateNamespace = CultBridge.MODID)
    public static void markerMakesGiveIdempotent(GameTestHelper helper) {
        BridgeRuntime rt = runtime(helper);
        MinecraftServer server = helper.getLevel().getServer();
        ServerPlayer p = mockPlayer(helper);
        String key = key();
        Actions.Result first = Actions.apply(rt, server, key, "give_items", p.getStringUUID(),
                Actions.giveParams("defer", STONE_TOOLS));
        helper.assertTrue("applied".equals(first.status), "first give: " + first.status + "/" + first.code);
        helper.assertTrue(first.durable, "forced player save should make the marker durable immediately");
        Actions.Result second = Actions.apply(rt, server, key, "give_items", p.getStringUUID(),
                Actions.giveParams("defer", STONE_TOOLS));
        helper.assertTrue("already_applied".equals(second.status), "second give: " + second.status);
        helper.assertTrue(p.getInventory().countItem(Items.STONE_PICKAXE) == 1, "pickaxe duplicated or missing");
        Actions.Result unknown = Actions.apply(rt, server, key(), "give_items", p.getStringUUID(),
                Actions.giveParams("defer", "minecraft:not_a_real_item", "1"));
        helper.assertTrue("failed".equals(unknown.status) && "unknown_item".equals(unknown.code), "unknown item");
        done(helper, p);
    }

    @GameTest(template = TEMPLATE, templateNamespace = CultBridge.MODID, timeoutTicks = 100)
    public static void actionsRunOnServerThread(GameTestHelper helper) {
        BridgeRuntime rt = runtime(helper);
        MinecraftServer server = helper.getLevel().getServer();
        ServerPlayer p = mockPlayer(helper);
        // Direct call from a foreign thread is refused.
        Actions.Result[] offThread = new Actions.Result[1];
        Thread t = new Thread(() -> offThread[0] = Actions.apply(rt, server, key(), "add_xp", p.getStringUUID(),
                xpParams()));
        t.start();
        try {
            t.join(5_000);
        } catch (InterruptedException ex) {
            Thread.currentThread().interrupt();
        }
        helper.assertTrue(offThread[0] != null && "failed".equals(offThread[0].status),
                "off-thread apply must be refused");
        // The bridge-thread entry point schedules onto the server thread.
        String key = key();
        JsonObject frame = new JsonObject();
        frame.addProperty("t", "action");
        frame.addProperty("key", key);
        frame.addProperty("kind", "add_xp");
        frame.addProperty("player", p.getStringUUID());
        frame.add("params", xpParams());
        new Thread(() -> Actions.submit(rt, frame)).start();
        helper.succeedWhen(() -> {
            JsonObject res = RESULTS.get(key);
            helper.assertTrue(res != null, "no result yet");
            helper.assertTrue("applied".equals(FrameCodec.str(res, "status", "")), "submit result: " + res);
            helper.assertTrue(p.experienceLevel == 2, "xp not applied");
            server.getPlayerList().remove(p);
        });
    }

    private static JsonObject xpParams() {
        JsonObject o = new JsonObject();
        o.addProperty("levels", 2);
        return o;
    }

    @GameTest(template = TEMPLATE, templateNamespace = CultBridge.MODID)
    public static void runCommandCannotOpOrStop(GameTestHelper helper) {
        BridgeRuntime rt = runtime(helper);
        MinecraftServer server = helper.getLevel().getServer();
        JsonObject op = new JsonObject();
        op.addProperty("command", "op test-mock-player");
        Actions.Result denied = Actions.apply(rt, server, key(), "run_command", null, op);
        helper.assertTrue("failed".equals(denied.status) && "command_denied".equals(denied.code),
                "op must be denied by the allowlist: " + denied.status + "/" + denied.code);
        CommandGate previous = rt.gate();
        try {
            // Even an allowlist that names op/stop cannot exceed permission level 2.
            rt.setGate(new CommandGate(List.of("op", "stop", "say"), 4));
            helper.assertTrue(rt.gate().permissionLevel() == 2, "permission level must clamp to 2");
            Actions.Result opRes = Actions.apply(rt, server, key(), "run_command", null, op);
            helper.assertTrue("failed".equals(opRes.status) && "command_failed".equals(opRes.code),
                    "op at level 2 must fail: " + opRes.status + "/" + opRes.code);
            JsonObject stop = new JsonObject();
            stop.addProperty("command", "stop");
            Actions.Result stopRes = Actions.apply(rt, server, key(), "run_command", null, stop);
            helper.assertTrue("failed".equals(stopRes.status), "stop at level 2 must fail: " + stopRes.status);
            helper.assertTrue(server.isRunning(), "server must still be running");
            JsonObject say = new JsonObject();
            say.addProperty("command", "say cultbridge gametest");
            String k = key();
            Actions.Result sayRes = Actions.apply(rt, server, k, "run_command", null, say);
            helper.assertTrue("applied".equals(sayRes.status), "say should run: " + sayRes.status + "/" + sayRes.code);
            Actions.Result again = Actions.apply(rt, server, k, "run_command", null, say);
            helper.assertTrue("already_applied".equals(again.status), "world marker should dedupe: " + again.status);
        } finally {
            rt.setGate(previous);
        }
        helper.succeed();
    }
}
