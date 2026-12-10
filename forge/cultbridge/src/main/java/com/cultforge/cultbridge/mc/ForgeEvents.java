package com.cultforge.cultbridge.mc;

import com.cultforge.cultbridge.core.EventRecord;
import com.mojang.brigadier.arguments.StringArgumentType;
import com.mojang.brigadier.context.CommandContext;
import net.minecraft.commands.CommandSourceStack;
import net.minecraft.commands.Commands;
import net.minecraft.network.chat.Component;
import net.minecraft.resources.ResourceLocation;
import net.minecraft.server.level.ServerPlayer;
import net.minecraft.world.entity.Entity;
import net.minecraft.world.entity.item.ItemEntity;
import net.minecraft.world.entity.player.Player;
import net.minecraft.world.item.ItemStack;
import net.minecraftforge.event.TickEvent;
import net.minecraftforge.event.RegisterCommandsEvent;
import net.minecraftforge.event.entity.item.ItemTossEvent;
import net.minecraftforge.event.entity.living.LivingDeathEvent;
import net.minecraftforge.event.entity.living.LivingEntityUseItemEvent;
import net.minecraftforge.event.entity.player.AdvancementEvent;
import net.minecraftforge.event.entity.player.EntityItemPickupEvent;
import net.minecraftforge.event.entity.player.PlayerEvent;
import net.minecraftforge.event.entity.player.PlayerXpEvent;
import net.minecraftforge.event.level.BlockEvent;
import net.minecraftforge.event.server.ServerStartedEvent;
import net.minecraftforge.event.server.ServerStoppedEvent;
import net.minecraftforge.event.server.ServerStoppingEvent;
import net.minecraftforge.eventbus.api.EventPriority;
import net.minecraftforge.eventbus.api.SubscribeEvent;
import net.minecraftforge.registries.ForgeRegistries;

import java.util.ArrayList;
import java.util.Arrays;
import java.util.IdentityHashMap;
import java.util.List;
import java.util.Map;
import java.util.UUID;

/**
 * Forge event handlers. They run on the server thread and only read a few fields, allocate a
 * small {@link EventRecord} and {@code offer()} it (never block, no I/O).
 */
public final class ForgeEvents {
    private final BridgeRuntime rt;

    public ForgeEvents(BridgeRuntime rt) {
        this.rt = rt;
    }

    private EventRecord rec(String type, ServerPlayer p, Map<String, Object> data) {
        int op = -1;
        if (p.getServer() != null) {
            op = p.getServer().getProfilePermissions(p.getGameProfile());
        }
        return new EventRecord(type, System.currentTimeMillis(), p.getStringUUID(), p.getGameProfile().getName(),
                p.gameMode.getGameModeForPlayer().getName(), op, p.level().dimension().location().toString(), data);
    }

    private static String id(ItemStack stack) {
        ResourceLocation k = ForgeRegistries.ITEMS.getKey(stack.getItem());
        return k == null ? null : k.toString();
    }

    // --- lifecycle --------------------------------------------------------------------------

    @SubscribeEvent
    public void onServerStarted(ServerStartedEvent event) {
        rt.onServerStarted(event.getServer());
    }

    @SubscribeEvent
    public void onServerStopping(ServerStoppingEvent event) {
        rt.onServerStopping();
    }

    @SubscribeEvent
    public void onServerStopped(ServerStoppedEvent event) {
        rt.onServerStopped();
    }

    // --- P1 ---------------------------------------------------------------------------------

    @SubscribeEvent
    public void onLogin(PlayerEvent.PlayerLoggedInEvent event) {
        if (!(event.getEntity() instanceof ServerPlayer p)) {
            return;
        }
        rt.sessionStart.put(p.getUUID(), System.currentTimeMillis());
        rt.online.add(p.getStringUUID());
        boolean first = p.getStats().getValue(net.minecraft.stats.Stats.CUSTOM.get(
                net.minecraft.stats.Stats.LEAVE_GAME)) == 0;
        rt.emit(rec("player_join", p, EventRecord.data("first_join", first)));
    }

    @SubscribeEvent
    public void onLogout(PlayerEvent.PlayerLoggedOutEvent event) {
        if (!(event.getEntity() instanceof ServerPlayer p)) {
            return;
        }
        Long start = rt.sessionStart.remove(p.getUUID());
        rt.online.remove(p.getStringUUID());
        long sessionS = start == null ? 0 : Math.max(0, (System.currentTimeMillis() - start) / 1000);
        rt.lastPlayerCommand.remove(p.getUUID());
        rt.emit(rec("player_leave", p, EventRecord.data("session_s", sessionS)));
    }

    /**
     * Vanilla quirk (spike S-b): when only part of a stack fits, Inventory.add returns false, so
     * the items that did fit are taken silently and ItemPickupEvent never fires. We remember the
     * stack size seen in the (pre) EntityItemPickupEvent and, at the end of the tick, report the
     * difference for entries that ItemPickupEvent did not already cover.
     */
    private record PendingPickup(ServerPlayer player, int before, String item, String source) {
    }

    private final Map<ItemEntity, PendingPickup> pendingPickups = new IdentityHashMap<>();

    private static String sourceOf(ItemEntity entity) {
        String tag = entity.getPersistentData().getString(Actions.SRC_TAG);
        return "player_drop".equals(tag) || "reward".equals(tag) ? tag : "world";
    }

    @SubscribeEvent(priority = EventPriority.LOWEST)
    public void onPrePickup(EntityItemPickupEvent event) {
        if (event.isCanceled() || !rt.wants("item_collected") || !(event.getEntity() instanceof ServerPlayer p)) {
            return;
        }
        ItemEntity entity = event.getItem();
        ItemStack stack = entity.getItem();
        String item = id(stack);
        if (item != null && stack.getCount() > 0) {
            pendingPickups.put(entity, new PendingPickup(p, stack.getCount(), item, sourceOf(entity)));
        }
    }

    @SubscribeEvent
    public void onServerTick(TickEvent.ServerTickEvent event) {
        if (event.phase != TickEvent.Phase.END || pendingPickups.isEmpty()) {
            return;
        }
        for (Map.Entry<ItemEntity, PendingPickup> e : pendingPickups.entrySet()) {
            ItemEntity entity = e.getKey();
            PendingPickup pp = e.getValue();
            int remaining = entity.isRemoved() ? 0 : entity.getItem().getCount();
            int taken = pp.before() - remaining;
            if (taken > 0) {
                rt.emit(rec("item_collected", pp.player(),
                        EventRecord.data("item", pp.item(), "count", taken, "source", pp.source())));
            }
        }
        pendingPickups.clear();
    }

    @SubscribeEvent
    public void onPickup(PlayerEvent.ItemPickupEvent event) {
        ItemEntity origin = event.getOriginalEntity();
        if (origin != null) {
            pendingPickups.remove(origin);
        }
        if (!rt.wants("item_collected") || !(event.getEntity() instanceof ServerPlayer p)) {
            return;
        }
        ItemStack stack = event.getStack();
        int count = stack.getCount();
        String item = id(stack);
        if (count <= 0 || item == null) {
            return;
        }
        String source = origin == null ? "world" : sourceOf(origin);
        rt.emit(rec("item_collected", p, EventRecord.data("item", item, "count", count, "source", source)));
    }

    @SubscribeEvent
    public void onToss(ItemTossEvent event) {
        // Tagging always happens (anti-farm), the event itself is subscription-gated.
        ItemEntity entity = event.getEntity();
        entity.getPersistentData().putString(Actions.SRC_TAG, "player_drop");
        if (!rt.wants("item_dropped") || !(event.getPlayer() instanceof ServerPlayer p)) {
            return;
        }
        ItemStack stack = entity.getItem();
        String item = id(stack);
        if (item != null && stack.getCount() > 0) {
            rt.emit(rec("item_dropped", p, EventRecord.data("item", item, "count", stack.getCount())));
        }
    }

    @SubscribeEvent(priority = EventPriority.LOWEST)
    public void onBreak(BlockEvent.BreakEvent event) {
        if (event.isCanceled() || !rt.wants("block_broken") || !(event.getPlayer() instanceof ServerPlayer p)) {
            return;
        }
        ResourceLocation k = ForgeRegistries.BLOCKS.getKey(event.getState().getBlock());
        if (k != null) {
            rt.emit(rec("block_broken", p, EventRecord.data("block", k.toString())));
        }
    }

    // --- P2 / P3 ----------------------------------------------------------------------------

    @SubscribeEvent(priority = EventPriority.LOWEST)
    public void onPlace(BlockEvent.EntityPlaceEvent event) {
        if (event.isCanceled() || !rt.wants("block_placed") || !(event.getEntity() instanceof ServerPlayer p)) {
            return;
        }
        ResourceLocation k = ForgeRegistries.BLOCKS.getKey(event.getPlacedBlock().getBlock());
        if (k != null) {
            rt.emit(rec("block_placed", p, EventRecord.data("block", k.toString())));
        }
    }

    @SubscribeEvent(priority = EventPriority.LOWEST)
    public void onDeath(LivingDeathEvent event) {
        if (event.isCanceled()) {
            return;
        }
        Entity victim = event.getEntity();
        Entity killer = event.getSource().getEntity();
        if (victim instanceof ServerPlayer p && rt.wants("player_death")) {
            String killerId = null;
            if (killer != null) {
                ResourceLocation k = ForgeRegistries.ENTITY_TYPES.getKey(killer.getType());
                killerId = k == null ? null : k.toString();
            }
            rt.emit(rec("player_death", p, EventRecord.data("cause", event.getSource().getMsgId(), "killer", killerId)));
        }
        if (killer instanceof ServerPlayer p && victim != killer && rt.wants("entity_killed")) {
            ResourceLocation k = ForgeRegistries.ENTITY_TYPES.getKey(victim.getType());
            if (k != null) {
                rt.emit(rec("entity_killed", p, EventRecord.data("entity", k.toString())));
            }
        }
    }

    @SubscribeEvent
    public void onRespawn(PlayerEvent.PlayerRespawnEvent event) {
        if (rt.wants("player_respawn") && event.getEntity() instanceof ServerPlayer p) {
            rt.emit(rec("player_respawn", p, EventRecord.data()));
        }
    }

    @SubscribeEvent
    public void onDimension(PlayerEvent.PlayerChangedDimensionEvent event) {
        if (rt.wants("dimension_changed") && event.getEntity() instanceof ServerPlayer p) {
            rt.emit(rec("dimension_changed", p, EventRecord.data(
                    "from", event.getFrom().location().toString(), "to", event.getTo().location().toString())));
        }
    }

    @SubscribeEvent(priority = EventPriority.LOWEST)
    public void onXp(PlayerXpEvent.XpChange event) {
        if (!event.isCanceled() && event.getAmount() != 0 && rt.wants("xp_changed")
                && event.getEntity() instanceof ServerPlayer p) {
            rt.emit(rec("xp_changed", p, EventRecord.data("amount", event.getAmount())));
        }
    }

    @SubscribeEvent(priority = EventPriority.LOWEST)
    public void onLevel(PlayerXpEvent.LevelChange event) {
        if (!event.isCanceled() && rt.wants("level_changed") && event.getEntity() instanceof ServerPlayer p) {
            int level = Math.max(0, p.experienceLevel + event.getLevels());
            rt.emit(rec("level_changed", p, EventRecord.data("level", level)));
        }
    }

    @SubscribeEvent
    public void onCrafted(PlayerEvent.ItemCraftedEvent event) {
        if (rt.wants("item_crafted") && event.getEntity() instanceof ServerPlayer p) {
            ItemStack s = event.getCrafting();
            String item = id(s);
            if (item != null && s.getCount() > 0) {
                rt.emit(rec("item_crafted", p, EventRecord.data("item", item, "count", s.getCount())));
            }
        }
    }

    @SubscribeEvent
    public void onSmelted(PlayerEvent.ItemSmeltedEvent event) {
        if (rt.wants("item_smelted") && event.getEntity() instanceof ServerPlayer p) {
            ItemStack s = event.getSmelting();
            String item = id(s);
            if (item != null && s.getCount() > 0) {
                rt.emit(rec("item_smelted", p, EventRecord.data("item", item, "count", s.getCount())));
            }
        }
    }

    @SubscribeEvent
    public void onConsumed(LivingEntityUseItemEvent.Finish event) {
        if (rt.wants("item_consumed") && event.getEntity() instanceof ServerPlayer p) {
            ItemStack s = event.getItem();
            String item = id(s);
            if (item != null) {
                rt.emit(rec("item_consumed", p, EventRecord.data("item", item, "count", Math.max(1, s.getCount()))));
            }
        }
    }

    @SubscribeEvent
    public void onAdvancement(AdvancementEvent.AdvancementEarnEvent event) {
        if (!rt.wants("advancement_earned") || !(event.getEntity() instanceof ServerPlayer p)) {
            return;
        }
        String adv = event.getAdvancement().getId().toString();
        if (!adv.contains(":recipes/")) {
            rt.emit(rec("advancement_earned", p, EventRecord.data("advancement", adv)));
        }
    }

    // --- durability / markers ---------------------------------------------------------------

    @SubscribeEvent
    public void onSave(PlayerEvent.SaveToFile event) {
        try {
            rt.onPlayerSaved(UUID.fromString(event.getPlayerUUID()));
        } catch (IllegalArgumentException ignored) {
            // not a UUID-named file
        }
    }

    @SubscribeEvent
    public void onClone(PlayerEvent.Clone event) {
        Player original = event.getOriginal();
        Markers.copy(original, event.getEntity());
    }

    // --- /missions --------------------------------------------------------------------------

    @SubscribeEvent
    public void onCommands(RegisterCommandsEvent event) {
        event.getDispatcher().register(Commands.literal("missions")
                .requires(src -> true)
                .executes(ctx -> missions(ctx, ""))
                .then(Commands.argument("args", StringArgumentType.greedyString())
                        .executes(ctx -> missions(ctx, StringArgumentType.getString(ctx, "args")))));
    }

    private int missions(CommandContext<CommandSourceStack> ctx, String raw) {
        ServerPlayer p = ctx.getSource().getPlayer();
        if (p == null) {
            ctx.getSource().sendFailure(Component.literal("/missions is for players"));
            return 0;
        }
        long now = System.currentTimeMillis();
        Long last = rt.lastPlayerCommand.get(p.getUUID());
        if (last != null && now - last < 1000) {
            p.sendSystemMessage(Component.literal("Please wait a moment before using /missions again."));
            return 0;
        }
        rt.lastPlayerCommand.put(p.getUUID(), now);
        List<String> args = new ArrayList<>();
        for (String a : Arrays.asList(raw.trim().split("\\s+"))) {
            if (!a.isEmpty() && args.size() < 8) {
                args.add(a.length() > 64 ? a.substring(0, 64) : a);
            }
        }
        rt.emit(rec("player_command", p, EventRecord.data("args", args)));
        return 1;
    }
}
