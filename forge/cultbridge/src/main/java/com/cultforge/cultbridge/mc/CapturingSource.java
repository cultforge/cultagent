package com.cultforge.cultbridge.mc;

import net.minecraft.commands.CommandSource;
import net.minecraft.network.chat.Component;

import java.util.ArrayList;
import java.util.Collections;
import java.util.List;

/** CommandSource that records feedback lines instead of printing them. */
public final class CapturingSource implements CommandSource {
    private static final int MAX_LINES = 32;
    private final List<String> lines = new ArrayList<>();

    @Override
    public void sendSystemMessage(Component message) {
        if (lines.size() < MAX_LINES) {
            String text = message.getString();
            lines.add(text.length() > 256 ? text.substring(0, 256) : text);
        }
    }

    @Override
    public boolean acceptsSuccess() {
        return true;
    }

    @Override
    public boolean acceptsFailure() {
        return true;
    }

    @Override
    public boolean shouldInformAdmins() {
        return false;
    }

    public List<String> lines() {
        return Collections.unmodifiableList(lines);
    }
}
