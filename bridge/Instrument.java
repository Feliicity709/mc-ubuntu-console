package mcconsole;

import java.lang.instrument.*;
import java.nio.file.*;
import java.security.ProtectionDomain;
import java.util.*;
import java.util.jar.JarFile;
import jdk.internal.org.objectweb.asm.*;

public final class Instrument {
    public static void install(Instrumentation inst) throws Exception {
        Path dir = Paths.get(Instrument.class.getProtectionDomain().getCodeSource().getLocation().toURI()).getParent();
        inst.appendToBootstrapClassLoaderSearch(new JarFile(dir.resolve("live-hook.jar").toFile()));
        inst.redefineModule(Object.class.getModule(), Set.of(),
            Map.of("jdk.internal.org.objectweb.asm", Set.of(Instrument.class.getModule())), Map.of(), Set.of(), Map.of());
        inst.addTransformer(new Hook());
    }
    static final class Hook implements ClassFileTransformer {
        public byte[] transform(ClassLoader loader, String name, Class<?> type, ProtectionDomain domain, byte[] bytes) {
            if (!"net/minecraft/server/MinecraftServer".equals(name)) return null;
            try {
                ClassReader reader = new ClassReader(bytes);
                ClassWriter writer = new ClassWriter(reader, 0);
                boolean[] found = {false};
                reader.accept(new ClassVisitor(Opcodes.ASM7, writer) {
                    public MethodVisitor visitMethod(int access,String method,String desc,String sig,String[] ex) {
                        MethodVisitor mv = super.visitMethod(access,method,desc,sig,ex);
                        if (!desc.equals("(Ljava/util/function/BooleanSupplier;)V") ||
                            !Set.of("a","tickServer","m_5705_","method_3748").contains(method)) return mv;
                        found[0] = true;
                        return new MethodVisitor(Opcodes.ASM7,mv) {
                            public void visitCode() {
                                super.visitCode();
                                super.visitVarInsn(Opcodes.ALOAD,0);
                                super.visitMethodInsn(Opcodes.INVOKESTATIC,"mcconsole/Live","tick","(Ljava/lang/Object;)V",false);
                            }
                            public void visitMaxs(int stack,int locals) { super.visitMaxs(Math.max(stack,1),locals); }
                        };
                    }
                },0);
                if (found[0]) return writer.toByteArray();
                System.err.println("[MC Console] Unsupported server tick method.");
            } catch (Throwable error) {System.err.println("[MC Console] Live bridge skipped: "+error);}
            return null;
        }
    }
}
