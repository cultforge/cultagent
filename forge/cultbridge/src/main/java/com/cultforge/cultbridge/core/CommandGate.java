package com.cultforge.cultbridge.core;

import java.util.Collection;
import java.util.Collections;
import java.util.LinkedHashSet;
import java.util.List;
import java.util.Locale;
import java.util.Set;

/**
 * Root-command allowlist and permission-level clamp for {@code run_command} actions.
 * Enforced inside the mod even if CultAgent is compromised.
 */
public final class CommandGate {
    public static final int MAX_PERMISSION_LEVEL = 2;
    public static final List<String> DEFAULT_ALLOWLIST = List.of(
            "give", "effect", "xp", "tp", "title", "tellraw", "playsound", "particle", "summon",
            "clear", "advancement");

    private final Set<String> allowed;
    private final int permissionLevel;

    public CommandGate(Collection<String> allowlist, int requestedLevel) {
        Set<String> set = new LinkedHashSet<>();
        for (String raw : allowlist) {
            String root = normalizeRoot(raw);
            if (root != null) {
                set.add(root);
            }
        }
        this.allowed = Collections.unmodifiableSet(set);
        this.permissionLevel = Math.max(0, Math.min(MAX_PERMISSION_LEVEL, requestedLevel));
    }

    public static CommandGate defaults() {
        return new CommandGate(DEFAULT_ALLOWLIST, MAX_PERMISSION_LEVEL);
    }

    /** Root literal of a command line ("/give @p x" -> "give"); null if malformed. */
    public static String rootOf(String command) {
        if (command == null) {
            return null;
        }
        String trimmed = command.strip();
        if (trimmed.startsWith("/")) {
            trimmed = trimmed.substring(1);
        }
        if (trimmed.isEmpty()) {
            return null;
        }
        int space = trimmed.indexOf(' ');
        String root = space < 0 ? trimmed : trimmed.substring(0, space);
        return normalizeRoot(root);
    }

    private static String normalizeRoot(String raw) {
        if (raw == null) {
            return null;
        }
        String root = raw.strip().toLowerCase(Locale.ROOT);
        // "minecraft:give" style namespaced roots are not allowed: keep it simple and strict.
        if (root.isEmpty() || !root.matches("[a-z0-9_]{1,32}")) {
            return null;
        }
        return root;
    }

    /** Null when allowed, otherwise a reason code. */
    public String check(String command) {
        if (command == null || command.isBlank()) {
            return "bad_params";
        }
        if (command.length() > 256 || command.indexOf('\n') >= 0 || command.indexOf('\r') >= 0) {
            return "bad_params";
        }
        String root = rootOf(command);
        if (root == null || !allowed.contains(root)) {
            return "command_denied";
        }
        return null;
    }

    public int permissionLevel() {
        return permissionLevel;
    }

    public Set<String> allowed() {
        return allowed;
    }

    /** Strip the optional leading slash (Brigadier dispatch wants the bare command). */
    public static String bare(String command) {
        String trimmed = command.strip();
        return trimmed.startsWith("/") ? trimmed.substring(1) : trimmed;
    }
}
