package com.cultforge.cultbridge;

import com.cultforge.cultbridge.mc.BridgeRuntime;
import com.cultforge.cultbridge.mc.ForgeEvents;
import com.mojang.logging.LogUtils;
import net.minecraftforge.common.MinecraftForge;
import net.minecraftforge.fml.common.Mod;
import net.minecraftforge.fml.loading.FMLEnvironment;
import net.minecraftforge.fml.loading.FMLPaths;
import org.slf4j.Logger;

import java.nio.file.Path;

/**
 * CultBridge: server-side-only Forge mod that emits structured gameplay events to CultAgent and
 * executes typed reward actions. Dormant unless CultAgent launched the server with
 * {@code CULTBRIDGE_ENDPOINT_FILE} set (or the GameTest harness enables test mode).
 */
@Mod(CultBridge.MODID)
public final class CultBridge {
    public static final String MODID = "cultbridge";
    public static final String VERSION = "1.0.0";
    private static final Logger LOG = LogUtils.getLogger();

    public CultBridge() {
        if (!FMLEnvironment.dist.isDedicatedServer()) {
            LOG.info("CultBridge: not a dedicated server, staying dormant");
            return;
        }
        String endpoint = System.getenv("CULTBRIDGE_ENDPOINT_FILE");
        boolean testMode = Boolean.getBoolean("cultbridge.gametest");
        Path serverDir = FMLPaths.GAMEDIR.get();
        BridgeRuntime runtime;
        if (endpoint != null && !endpoint.isBlank()) {
            runtime = BridgeRuntime.live(serverDir, Path.of(endpoint), System.getenv("CULTBRIDGE_SERVER_ID"));
        } else if (testMode) {
            runtime = BridgeRuntime.testMode(serverDir);
        } else {
            LOG.info("CultBridge: CULTBRIDGE_ENDPOINT_FILE not set, staying dormant");
            return;
        }
        if (runtime == null) {
            return;
        }
        MinecraftForge.EVENT_BUS.register(new ForgeEvents(runtime));
        LOG.info("CultBridge {} active ({})", VERSION, testMode && endpoint == null ? "test mode" : "bridge");
    }
}
