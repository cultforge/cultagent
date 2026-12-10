package com.cultforge.cultbridge.mc;

import net.minecraft.nbt.CompoundTag;
import net.minecraft.server.MinecraftServer;
import net.minecraft.world.level.saveddata.SavedData;

import java.util.UUID;

/**
 * Overworld SavedData {@code cultbridge_world}: a random world_id (rollback detection) and the
 * marker set for world-level actions (best-effort exactly-once).
 */
public final class WorldData extends SavedData {
    private static final String NAME = "cultbridge_world";
    private String worldId;
    private final CompoundTag markers;

    private WorldData(String worldId, CompoundTag markers) {
        this.worldId = worldId;
        this.markers = markers;
    }

    private static WorldData create() {
        WorldData d = new WorldData(UUID.randomUUID().toString(), new CompoundTag());
        d.setDirty();
        return d;
    }

    private static WorldData load(CompoundTag tag) {
        String id = tag.getString("world_id");
        if (id.isEmpty()) {
            id = UUID.randomUUID().toString();
        }
        return new WorldData(id, tag.getCompound("markers"));
    }

    public static WorldData get(MinecraftServer server) {
        return server.overworld().getDataStorage().computeIfAbsent(WorldData::load, WorldData::create, NAME);
    }

    public String worldId() {
        return worldId;
    }

    public boolean hasMarker(String key) {
        return markers.contains(key);
    }

    public void putMarker(String key, long now) {
        markers.putLong(key, now);
        Markers.prune(markers, now);
        setDirty();
    }

    @Override
    public CompoundTag save(CompoundTag tag) {
        tag.putString("world_id", worldId);
        tag.put("markers", markers.copy());
        return tag;
    }
}
