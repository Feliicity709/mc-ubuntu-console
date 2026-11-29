package mcconsole;
import java.lang.instrument.Instrumentation;

public final class Agent {
    public static void premain(String options, Instrumentation inst) {
        if (System.getenv("MC_CONSOLE_BRIDGE") == null) return;
        try {
            Class.forName("java.lang.Module");
            Class.forName("mcconsole.Instrument").getMethod("install", Instrumentation.class).invoke(null, inst);
        } catch (Throwable e) {
            System.err.println("[MC Console] Live map unavailable: " + e);
        }
    }
}
