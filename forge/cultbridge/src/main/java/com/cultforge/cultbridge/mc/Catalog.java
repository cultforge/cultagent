package com.cultforge.cultbridge.mc;

import com.cultforge.cultbridge.core.FrameCodec;
import net.minecraft.core.registries.BuiltInRegistries;
import net.minecraft.resources.ResourceLocation;
import net.minecraft.server.MinecraftServer;
import net.minecraft.world.item.Item;
import net.minecraft.world.item.ItemStack;
import net.minecraft.world.item.crafting.Ingredient;
import net.minecraft.world.item.crafting.Recipe;
import net.minecraftforge.registries.ForgeRegistries;

import java.io.ByteArrayOutputStream;
import java.io.IOException;
import java.nio.charset.StandardCharsets;
import java.security.MessageDigest;
import java.security.NoSuchAlgorithmException;
import java.util.ArrayList;
import java.util.Base64;
import java.util.Collections;
import java.util.LinkedHashMap;
import java.util.LinkedHashSet;
import java.util.List;
import java.util.Locale;
import java.util.Map;
import java.util.Set;
import java.util.zip.GZIPOutputStream;

/**
 * Item and recipe catalog for rule validation and the Mission Planner's valuation. Captured on
 * the server thread (plain lists), encoded (JSON + gzip + base64 chunks + sha256) off-thread.
 */
public final class Catalog {
    public static final int CHUNK_CHARS = 128 * 1024;

    private Catalog() {
    }

    public record Snapshot(List<Map<String, Object>> items, List<Map<String, Object>> recipes) {
    }

    public record Result(String itemsHash, String recipesHash, List<String> itemFrames, List<String> recipeFrames) {
        public static final Result EMPTY = new Result("", "", List.of(), List.of());
    }

    /** Server thread. Sorted by id so the hash is stable for an unchanged modset. */
    public static Snapshot capture(MinecraftServer server) {
        List<Map<String, Object>> items = new ArrayList<>();
        for (Item item : ForgeRegistries.ITEMS) {
            ResourceLocation id = ForgeRegistries.ITEMS.getKey(item);
            if (id == null) {
                continue;
            }
            ItemStack stack = new ItemStack(item);
            Map<String, Object> m = new LinkedHashMap<>();
            m.put("id", id.toString());
            m.put("rarity", stack.getRarity().name().toLowerCase(Locale.ROOT));
            m.put("max_stack", stack.getMaxStackSize());
            List<String> tags = new ArrayList<>();
            BuiltInRegistries.ITEM.wrapAsHolder(item).tags().forEach(t -> tags.add("#" + t.location()));
            Collections.sort(tags);
            m.put("tags", tags);
            items.add(m);
        }
        items.sort((a, b) -> ((String) a.get("id")).compareTo((String) b.get("id")));
        List<Map<String, Object>> recipes = new ArrayList<>();
        for (Recipe<?> r : server.getRecipeManager().getRecipes()) {
            ItemStack out;
            try {
                out = r.getResultItem(server.registryAccess());
            } catch (RuntimeException ex) {
                continue;
            }
            if (out == null || out.isEmpty()) {
                continue;
            }
            List<List<String>> inputs = new ArrayList<>();
            for (Ingredient ing : r.getIngredients()) {
                if (ing.isEmpty()) {
                    continue;
                }
                Set<String> alts = new LinkedHashSet<>();
                for (ItemStack s : ing.getItems()) {
                    ResourceLocation k = ForgeRegistries.ITEMS.getKey(s.getItem());
                    if (k != null) {
                        alts.add(k.toString());
                    }
                    if (alts.size() >= 64) {
                        break;
                    }
                }
                if (!alts.isEmpty()) {
                    inputs.add(new ArrayList<>(alts));
                }
            }
            Map<String, Object> m = new LinkedHashMap<>();
            m.put("id", r.getId().toString());
            m.put("type", String.valueOf(BuiltInRegistries.RECIPE_TYPE.getKey(r.getType())));
            m.put("out", String.valueOf(ForgeRegistries.ITEMS.getKey(out.getItem())));
            m.put("count", out.getCount());
            m.put("in", inputs);
            recipes.add(m);
        }
        recipes.sort((a, b) -> ((String) a.get("id")).compareTo((String) b.get("id")));
        return new Snapshot(items, recipes);
    }

    public static Result encode(Snapshot snap) throws IOException {
        byte[] items = FrameCodec.GSON.toJson(snap.items()).getBytes(StandardCharsets.UTF_8);
        byte[] recipes = FrameCodec.GSON.toJson(snap.recipes()).getBytes(StandardCharsets.UTF_8);
        String ih = sha256(items);
        String rh = sha256(recipes);
        return new Result(ih, rh, chunks("items", ih, gzip(items)), chunks("recipes", rh, gzip(recipes)));
    }

    static List<String> chunks(String kind, String hash, byte[] gz) {
        String b64 = Base64.getEncoder().encodeToString(gz);
        int n = Math.max(1, (b64.length() + CHUNK_CHARS - 1) / CHUNK_CHARS);
        List<String> out = new ArrayList<>(n);
        for (int i = 0; i < n; i++) {
            int from = i * CHUNK_CHARS;
            int to = Math.min(b64.length(), from + CHUNK_CHARS);
            out.add(FrameCodec.catalogChunk(kind, hash, i, n, b64.substring(from, to)));
        }
        return out;
    }

    static byte[] gzip(byte[] raw) throws IOException {
        ByteArrayOutputStream bos = new ByteArrayOutputStream(raw.length / 4 + 64);
        try (GZIPOutputStream gz = new GZIPOutputStream(bos)) {
            gz.write(raw);
        }
        return bos.toByteArray();
    }

    static String sha256(byte[] data) {
        try {
            MessageDigest md = MessageDigest.getInstance("SHA-256");
            StringBuilder sb = new StringBuilder(64);
            for (byte b : md.digest(data)) {
                sb.append(String.format("%02x", b));
            }
            return sb.toString();
        } catch (NoSuchAlgorithmException ex) {
            throw new IllegalStateException(ex);
        }
    }
}
