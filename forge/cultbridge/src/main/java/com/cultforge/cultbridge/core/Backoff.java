package com.cultforge.cultbridge.core;

import java.util.Random;

/** Exponential reconnect backoff with full jitter (0.5 s doubling to a 30 s cap). */
public final class Backoff {
    private final long baseMs;
    private final long capMs;
    private final Random random;
    private int attempt;

    public Backoff(long baseMs, long capMs, Random random) {
        this.baseMs = baseMs;
        this.capMs = capMs;
        this.random = random;
    }

    public Backoff() {
        this(500, 30_000, new Random());
    }

    /** Upper bound of the delay window for the current attempt (before jitter). */
    public long ceilingMs() {
        long ceiling = baseMs;
        for (int i = 0; i < attempt && ceiling < capMs; i++) {
            ceiling *= 2;
        }
        return Math.min(ceiling, capMs);
    }

    /** Returns the next delay (uniform in [0, ceiling]) and advances the attempt counter. */
    public long nextDelayMs() {
        long ceiling = ceilingMs();
        attempt++;
        return (long) (random.nextDouble() * (ceiling + 1));
    }

    public void reset() {
        attempt = 0;
    }

    public int attempts() {
        return attempt;
    }
}
