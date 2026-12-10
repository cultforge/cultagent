package com.cultforge.cultbridge.mc;

import com.mojang.logging.LogUtils;
import net.minecraft.server.MinecraftServer;
import net.minecraft.server.level.ServerPlayer;
import net.minecraft.server.players.PlayerList;
import org.slf4j.Logger;

import java.lang.reflect.Method;

/**
 * Forces a single player's data file to be written ({@code PlayerList.save(ServerPlayer)}, which is
 * protected; SRG name {@code m_6765_}). Looked up reflectively under both the dev (official) and
 * production (SRG) names so no access transformer is needed. If unavailable, correctness still
 * holds: the marker becomes durable on the next autosave/logout ({@code PlayerEvent.SaveToFile}).
 */
public final class PlayerSaver {
    private static final Logger LOG = LogUtils.getLogger();
    private static volatile Method method;
    private static volatile boolean resolved;

    private PlayerSaver() {
    }

    private static Method resolve() {
        if (resolved) {
            return method;
        }
        synchronized (PlayerSaver.class) {
            if (!resolved) {
                for (String name : new String[] {"m_6765_", "save"}) {
                    try {
                        Method m = PlayerList.class.getDeclaredMethod(name, ServerPlayer.class);
                        m.setAccessible(true);
                        method = m;
                        break;
                    } catch (ReflectiveOperationException | RuntimeException ignored) {
                        // try next name
                    }
                }
                if (method == null) {
                    LOG.warn("CultBridge: PlayerList.save(ServerPlayer) not accessible; rewards become "
                            + "durable on the next player save instead of immediately");
                }
                resolved = true;
            }
        }
        return method;
    }

    /** Server thread only. Returns true when the save was performed. */
    public static boolean save(MinecraftServer server, ServerPlayer player) {
        Method m = resolve();
        if (m == null) {
            return false;
        }
        try {
            m.invoke(server.getPlayerList(), player);
            return true;
        } catch (ReflectiveOperationException | RuntimeException ex) {
            LOG.warn("CultBridge: forced player save failed: {}", ex.toString());
            return false;
        }
    }
}
