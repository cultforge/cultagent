package com.cultforge.cultbridge.mc;

import net.minecraft.nbt.CompoundTag;
import net.minecraft.nbt.Tag;
import net.minecraft.world.entity.player.Player;

import java.util.ArrayList;
import java.util.List;

/**
 * Idempotency markers stored in the player's persisted NBT
 * ({@code PlayerPersisted.cultbridge.m}: action_key -> applied_at millis). They are written in the
 * same {@code playerdata/<uuid>.dat} save as the inventory, so marker and reward live or die
 * together across crashes.
 */
public final class Markers {
    public static final int MAX_ENTRIES = 512;
    public static final long MAX_AGE_MS = 30L * 24 * 3600 * 1000;
    private static final String ROOT = "cultbridge";
    private static final String MAP = "m";

    private Markers() {
    }

    private static CompoundTag persisted(Player player) {
        CompoundTag data = player.getPersistentData();
        if (!data.contains(Player.PERSISTED_NBT_TAG, Tag.TAG_COMPOUND)) {
            data.put(Player.PERSISTED_NBT_TAG, new CompoundTag());
        }
        return data.getCompound(Player.PERSISTED_NBT_TAG);
    }

    private static CompoundTag markers(Player player) {
        CompoundTag persisted = persisted(player);
        if (!persisted.contains(ROOT, Tag.TAG_COMPOUND)) {
            persisted.put(ROOT, new CompoundTag());
        }
        CompoundTag root = persisted.getCompound(ROOT);
        if (!root.contains(MAP, Tag.TAG_COMPOUND)) {
            root.put(MAP, new CompoundTag());
        }
        return root.getCompound(MAP);
    }

    public static boolean has(Player player, String key) {
        return markers(player).contains(key);
    }

    public static void put(Player player, String key, long now) {
        CompoundTag m = markers(player);
        m.putLong(key, now);
        prune(m, now);
    }

    static void prune(CompoundTag m, long now) {
        List<String> expired = new ArrayList<>();
        for (String k : m.getAllKeys()) {
            if (now - m.getLong(k) > MAX_AGE_MS) {
                expired.add(k);
            }
        }
        expired.forEach(m::remove);
        while (m.size() > MAX_ENTRIES) {
            String oldest = null;
            long oldestAt = Long.MAX_VALUE;
            for (String k : m.getAllKeys()) {
                long at = m.getLong(k);
                if (at < oldestAt) {
                    oldestAt = at;
                    oldest = k;
                }
            }
            if (oldest == null) {
                break;
            }
            m.remove(oldest);
        }
    }

    /** Defence in depth: Forge already copies PlayerPersisted on clone; make sure markers survive. */
    public static void copy(Player from, Player to) {
        CompoundTag src = persisted(from);
        if (!src.contains(ROOT, Tag.TAG_COMPOUND)) {
            return;
        }
        CompoundTag dst = persisted(to);
        if (!dst.contains(ROOT, Tag.TAG_COMPOUND)) {
            dst.put(ROOT, src.getCompound(ROOT).copy());
            return;
        }
        CompoundTag srcM = src.getCompound(ROOT).getCompound(MAP);
        CompoundTag dstM = markers(to);
        for (String k : srcM.getAllKeys()) {
            if (!dstM.contains(k)) {
                dstM.putLong(k, srcM.getLong(k));
            }
        }
    }
}
