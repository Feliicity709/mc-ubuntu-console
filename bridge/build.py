"""Build with a JDK 17 or newer. The runtime uses the ASM supplied by the JDK."""
from pathlib import Path
import os, subprocess, tempfile, zipfile
root=Path(__file__).resolve().parent
with tempfile.TemporaryDirectory() as d:
    javac=os.environ.get('JAVAC','javac')
    subprocess.run([javac,'--release','8','-encoding','UTF-8','-d',d,str(root/'Agent.java')],check=True)
    import json
    mapping=Path(d)/'Names.java'
    mapping.write_text('package mcconsole; final class Names {static final String TABLE='+
                       json.dumps((root/'names.tsv').read_text())+'; static final String COLORS='+
                       json.dumps((root.parent/'terrain-colors.tsv').read_text(encoding='utf-8'))+';}',encoding='utf-8')
    subprocess.run([javac,'-source','11','-target','11','--add-exports','java.base/jdk.internal.org.objectweb.asm=ALL-UNNAMED','-encoding','UTF-8','-d',d,*map(str,[root/'Instrument.java',root/'Live.java',mapping])],check=True)
    for jar,pattern in [('live-agent.jar','*.class'),('live-hook.jar','Live*.class')]:
        with zipfile.ZipFile(root.parent/jar,'w',zipfile.ZIP_DEFLATED) as z:
            if jar=='live-agent.jar':z.writestr('META-INF/MANIFEST.MF','Manifest-Version: 1.0\r\nPremain-Class: mcconsole.Agent\r\n\r\n')
            for f in (Path(d)/'mcconsole').glob(pattern):
                if jar=='live-agent.jar' and (f.name.startswith('Live') or f.name=='Names.class'):continue
                z.write(f,f.relative_to(d))
            if jar=='live-hook.jar':z.write(Path(d)/'mcconsole/Names.class','mcconsole/Names.class')
