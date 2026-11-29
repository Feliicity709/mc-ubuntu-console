package mcconsole;

import java.io.*;
import java.lang.reflect.*;
import java.net.*;
import java.nio.charset.StandardCharsets;
import java.security.MessageDigest;
import java.util.*;
import java.util.concurrent.*;
import java.nio.file.*;

public final class Live {
    private static volatile boolean started;
    private static final List<View> views = new CopyOnWriteArrayList<>();
    private static final ArrayBlockingQueue<Request> requests = new ArrayBlockingQueue<>(16);
    private static final Semaphore clients = new Semaphore(12);
    private static int turn, tick;
    private static Access access;
    private static final Base64.Encoder b64 = Base64.getEncoder();
    private static final class Camera {
        final String dim, follow;
        final int x,z,r;
        Camera(String[] args) {
            dim=args[1]; x=Integer.parseInt(args[2]); z=Integer.parseInt(args[3]); r=Integer.parseInt(args[4]); follow=args[5];
            if (r<1 || r>6 || Math.abs((long)x)>1875000 || Math.abs((long)z)>1875000) throw new IllegalArgumentException();
        }
    }
    private static final class View {
        final ArrayBlockingQueue<String> output = new ArrayBlockingQueue<>(128);
        final Map<Long,Integer> hashes = new HashMap<>();
        final String id;
        volatile Camera camera;
        final ArrayDeque<Long> entering=new ArrayDeque<>();
        int index, r, cx=Integer.MIN_VALUE, cz=Integer.MIN_VALUE;
        String dimension="";
        volatile boolean broken;
        View(String[] args) {
            camera=new Camera(args);
            id=args.length==7?args[6]:"";
        }
        void position(String dim,int x,int z,int radius) {
            boolean changed=!dimension.equals(dim);
            if(!changed && x==cx && z==cz && radius==r)return;
            if(changed)hashes.clear();
            hashes.keySet().removeIf(k->Math.max(Math.abs((int)(k>>32)-x),Math.abs(k.intValue()-z))>radius);
            cx=x;cz=z;r=radius;dimension=dim;index=0;entering.clear();
            // Inspect the new strip before revisiting unchanged tiles, centre first.
            for(int ring=0;ring<=r;ring++)for(int dz=-ring;dz<=ring;dz++)for(int dx=-ring;dx<=ring;dx++){
                if(Math.max(Math.abs(dx),Math.abs(dz))!=ring)continue;
                long key=((long)(cx+dx)<<32)^((cz+dz)&0xffffffffL);
                if(!hashes.containsKey(key))entering.addLast(key);
            }
        }
        void offer(String value) {if (!output.offer(value)) broken=true;}
    }
    private static final class Request {
        String text; int cursor;
        final CompletableFuture<String> reply=new CompletableFuture<>();
    }
    public static void tick(Object server) {
        if (!started) {
            started=true;
            Thread t=new Thread(Live::listen,"MC Console bridge"); t.setDaemon(true); t.start();
        }
        if (views.isEmpty() && requests.isEmpty()) return;
        try {
            if (access==null) access=new Access(server);
            Request req=requests.poll();
            if(req!=null && !req.reply.isDone()) {
                try {access.complete(req);} catch(Throwable e){req.reply.complete(error(e));}
            }
            if(views.isEmpty()) return;
            List<View> active=List.copyOf(views);
            if(active.isEmpty())return;
            int selected=Math.floorMod(turn++,active.size());
            List<?> players=(List<?>)access.players.invoke(access.playerList.invoke(server));
            Map<String,Object> levels=new HashMap<>();
            for(Object level:(Iterable<?>)access.levels.invoke(server))levels.put(access.dimension(level),level);
            StringJoiner points=new StringJoiner(",","[","]");
            Map<String,Object[]> positions=new HashMap<>();
            for(Object player:players){
                String name=(String)access.profileName.invoke(access.profile.invoke(player));
                double x=(double)access.x.invoke(player), z=(double)access.z.invoke(player);
                String dim=access.dimension(access.level.invoke(player));
                points.add("["+q(name)+","+x+","+z+","+q(dim)+"]");
                positions.put(name,new Object[]{dim,(int)Math.floor(x/16),(int)Math.floor(z/16)});
            }
            StringJoiner dimensions=new StringJoiner(",","[","]");
            for(String id:levels.keySet())dimensions.add(q(id));
            String body="\",\"tick\":"+(++tick)+",\"players\":"+points+",\"dimensions\":"+dimensions;
            for(int i=0;i<active.size();i++){
                View v=active.get(i);
                Camera camera=v.camera;
                String dimension=camera.dim;
                int cx=camera.x, cz=camera.z;
                Object[] target=positions.get(camera.follow);
                if(target!=null){dimension=(String)target[0];cx=(int)target[1];cz=(int)target[2];}
                Object level=levels.get(dimension);
                if(level==null){v.offer("{\"error\":\"所选维度当前未加载\"}");views.remove(v);continue;}
                if(target==null && !camera.follow.isEmpty() && !camera.follow.equals("@spawn") && v.cx!=Integer.MIN_VALUE){
                    cx=v.cx;cz=v.cz;dimension=v.dimension;level=levels.get(dimension);
                    if(level==null)continue;
                }
                if(target==null && camera.follow.equals("@spawn")){
                    Object spawn=access.spawn.invoke(level);cx=((int)access.blockX.invoke(spawn))>>4;cz=((int)access.blockZ.invoke(spawn))>>4;
                }
                v.position(dimension,cx,cz,camera.r);
                v.offer("{\"kind\":\"players"+body+",\"dim\":"+q(dimension)+",\"cx\":"+cx+",\"cz\":"+cz+"}");
                if(i==selected && !v.broken)access.tile(v,level);
            }
        } catch(Throwable e){
            String msg=error(e);
            for(View v:views){v.offer(msg);views.remove(v);}
            Request r;while((r=requests.poll())!=null)r.reply.complete(msg);
        }
    }
    static String q(String text){
        StringBuilder b=new StringBuilder("\"");
        for(char c:text.toCharArray()){
            if(c=='"' || c=='\\')b.append('\\');
            if(c<32)b.append(String.format("\\u%04x",(int)c));else b.append(c);
        }
        return b.append('"').toString();
    }
    static String error(Throwable e){
        Throwable t=e instanceof InvocationTargetException && e.getCause()!=null ? e.getCause():e;
        return "{\"error\":"+q("实时组件："+t.toString()+(t.getStackTrace().length>0?" ("+t.getStackTrace()[0]+")":""))+"}";
    }
    private static void listen(){
        try(ServerSocket listener=new ServerSocket(0,12,InetAddress.getByName("127.0.0.1"))){
            Path file=Paths.get(System.getenv("MC_CONSOLE_BRIDGE"));
            Path tmp=Files.createTempFile(file.getParent(),"port-",null);
            Files.writeString(tmp,""+listener.getLocalPort()); Files.move(tmp,file,StandardCopyOption.ATOMIC_MOVE,StandardCopyOption.REPLACE_EXISTING);
            while(true){
                Socket s=listener.accept();
                if(!clients.tryAcquire()){s.close();continue;}
                Thread t=new Thread(()->serve(s),"MC Console viewer");t.setDaemon(true);t.start();
            }
        } catch(Exception e){System.err.println("[MC Console] "+e);}
    }
    private static String readLine(InputStream in,int limit)throws IOException{
        ByteArrayOutputStream b=new ByteArrayOutputStream();
        for(int i=0;i<limit;i++){
            int n=in.read();if(n<0)throw new EOFException();if(n==10)return b.toString("UTF-8");b.write(n);
        }
        throw new IOException("Oversize line");
    }
    private static void serve(Socket socket){
        View view=null;
        try(Socket s=socket){
            s.setSoTimeout(3000);s.setTcpNoDelay(true);
            InputStream in=new BufferedInputStream(s.getInputStream());
            String secret=System.getenv("MC_CONSOLE_SECRET");
            if(!MessageDigest.isEqual(secret.getBytes(StandardCharsets.UTF_8),readLine(in,128).getBytes(StandardCharsets.UTF_8)))return;
            String[] args=readLine(in,16384).split(" ",-1);
            BufferedWriter out=new BufferedWriter(new OutputStreamWriter(s.getOutputStream(),StandardCharsets.UTF_8));
            if(args[0].equals("COMPLETE") && args.length==3){
                Request r=new Request();r.text=new String(Base64.getDecoder().decode(args[2]),StandardCharsets.UTF_8);r.cursor=Integer.parseInt(args[1]);
                if(!requests.offer(r))return;
                try{out.write(r.reply.get(3,TimeUnit.SECONDS));out.newLine();out.flush();}
                finally{r.reply.cancel(false);requests.remove(r);}
            } else if(args[0].equals("MOVE") && args.length==7){
                Camera camera=new Camera(args);
                boolean found=false;
                for(View candidate:views){
                    if(!candidate.id.isEmpty() && candidate.id.equals(args[6])){
                        candidate.camera=camera;found=true;break;
                    }
                }
                out.write(found?"{\"ok\":true}":"{\"ok\":false}");out.newLine();out.flush();
            } else if(args[0].equals("LIVE") && (args.length==6 || args.length==7)){
                view=new View(args);views.add(view);
                while(true){
                    String msg=view.output.poll(5,TimeUnit.SECONDS);
                    if(msg==null || view.broken)return;
                    out.write(msg);out.newLine();out.flush();
                    if(msg.startsWith("{\"error\""))return;
                }
            }
        } catch(Exception ignored){} finally{if(view!=null)views.remove(view);clients.release();}
    }

    static final class Access {
        final Object server;
        final ClassLoader loader;
        final Map<String,List<String>> names=new HashMap<>();
        final Map<String,Class<?>> types=new HashMap<>();
        final Method players,playerList,profile,profileName,x,z,level,dim,key,levels,spawn,blockX,blockZ;
        Method chunks,chunk,height,block,getBlock,holder,holderKey,commands,dispatcher,source,parse,suggest,list,range,start,end,text;
        Object surface;
        Constructor<?> pos;
        final IdentityHashMap<Object,Integer> blockColors=new IdentityHashMap<>();
        final List<String[]> colorRules=new ArrayList<>();

        int terrainColor(Object state)throws Exception{
            Object type=getBlock.invoke(state);
            Integer cached=blockColors.get(type);
            if(cached!=null)return cached;
            String id=key.invoke(holderKey.invoke(holder.invoke(type))).toString();
            String path=id.substring(id.indexOf(':')+1);
            for(String[] rule:colorRules){
                for(int i=1;i<rule.length;i++){
                    String token=rule[i];
                    if(token.equals("*") || (token.startsWith("=")?path.equals(token.substring(1)):path.contains(token))){
                        int value=Integer.parseInt(rule[0],16);
                        blockColors.put(type,value);
                        return value;
                    }
                }
            }
            throw new IllegalStateException("Missing terrain palette fallback");
        }
        Access(Object server)throws Exception{
            this.server=server;loader=server.getClass().getClassLoader();
            try(BufferedReader rd=new BufferedReader(new StringReader(Names.TABLE))){
                String row;while((row=rd.readLine())!=null){String[] s=row.split("\t");names.computeIfAbsent(s[0],k->new ArrayList<>()).addAll(Arrays.asList(s).subList(1,s.length));}
            }
            players=m("PlayerList.getPlayers");playerList=m("MinecraftServer.getPlayerList");profile=m("Player.getGameProfile");
            profileName=profile.getReturnType().getMethod("getName");x=m("Entity.getX");z=m("Entity.getZ");
            level=m("Entity.level");dim=m("Level.dimension");key=m("ResourceKey.location");levels=m("MinecraftServer.getAllLevels");
            spawn=m("Level.getSharedSpawnPos");blockX=m("Vec3i.getX");blockZ=m("Vec3i.getZ");
        }
        Class<?> cls(String key)throws Exception{
            if(types.containsKey(key))return types.get(key);
            for(String name:names.get(key)){
                try{Class<?> c=Class.forName(name,false,loader);types.put(key,c);return c;}catch(ClassNotFoundException ignored){}
            }
            throw new ClassNotFoundException(key);
        }
        Method m(String key,Class<?>...args)throws Exception{
            Class<?> owner=cls(key.split("\\.")[0]);
            for(String n:names.get(key)){try{return owner.getMethod(n,args);}catch(NoSuchMethodException ignored){}}
            throw new NoSuchMethodException(key);
        }
        Field field(String key)throws Exception{
            Class<?> owner=cls(key.split("\\.")[0]);for(String n:names.get(key)){try{return owner.getField(n);}catch(NoSuchFieldException ignored){}}
            throw new NoSuchFieldException(key);
        }
        Class<?> brig(String suffix)throws Exception{return Class.forName("com.mojang.brigadier."+suffix,false,loader);}
        String dimension(Object world)throws Exception{return key.invoke(dim.invoke(world)).toString();}
        void complete(Request r)throws Exception{
            if(text==null){
                commands=m("MinecraftServer.getCommands");dispatcher=m("Commands.getDispatcher");source=m("MinecraftServer.createCommandSourceStack");
                Class<?> d=brig("CommandDispatcher");parse=d.getMethod("parse",String.class,Object.class);suggest=d.getMethod("getCompletionSuggestions",brig("ParseResults"),int.class);
                Class<?> suggestions=brig("suggestion.Suggestions");list=suggestions.getMethod("getList");range=suggestions.getMethod("getRange");
                start=brig("context.StringRange").getMethod("getStart");end=brig("context.StringRange").getMethod("getEnd");text=brig("suggestion.Suggestion").getMethod("getText");
            }
            Object d=dispatcher.invoke(commands.invoke(server));Object parsed=parse.invoke(d,r.text,source.invoke(server));
            CompletableFuture<?> pending=(CompletableFuture<?>)suggest.invoke(d,parsed,r.cursor);
            pending.whenComplete((values,err)->{
                if(r.reply.isDone())return;
                try{
                    if(err!=null){r.reply.complete(error(err));return;}
                    Object span=range.invoke(values);StringJoiner items=new StringJoiner(",","[","]");
                    int n=0;for(Object item:(List<?>)list.invoke(values)){if(n++>=100)break;items.add(q((String)text.invoke(item)));}
                    int a=r.text.codePointCount(0,(int)start.invoke(span)),b=r.text.codePointCount(0,(int)end.invoke(span));
                    r.reply.complete("{\"start\":"+a+",\"end\":"+b+",\"items\":"+items+"}");
                } catch(Exception e){r.reply.complete(error(e));}
            });
        }
        void tile(View v,Object world)throws Exception{
            if(pos==null){
                chunks=m("ServerLevel.getChunkSource");chunk=m("ChunkSource.getChunkNow",int.class,int.class);
                height=m("ChunkAccess.getHeight",cls("Heightmap$Types"),int.class,int.class);block=m("BlockGetter.getBlockState",cls("BlockPos"));
                getBlock=m("BlockBehaviour$BlockStateBase.getBlock");holder=m("Block.builtInRegistryHolder");holderKey=m("Holder$Reference.key");
                for(String row:Names.COLORS.split("\n")){
                    row=row.trim();
                    if(!row.isEmpty() && !row.startsWith("#"))colorRules.add(row.split("\\s+"));
                }
                surface=field("Heightmap$Types.WORLD_SURFACE").get(null);pos=cls("BlockPos").getConstructor(int.class,int.class,int.class);
            }
            // Visit the centre first. getChunkNow only returns an already loaded full chunk.
            int side=2*v.r+1, i=(v.index++ % (side*side)+side*side/2)%(side*side);
            if(v.index>=side*side)v.index=0;
            int tx=v.cx+i%side-v.r,tz=v.cz+i/side-v.r;
            if(!v.entering.isEmpty()){
                long key=v.entering.removeFirst();tx=(int)(key>>32);tz=(int)key;
            }
            Object c=chunk.invoke(chunks.invoke(world),tx,tz);
            byte[] pixels=new byte[c==null?0:768];
            if(c!=null){
                int prev=0;
                for(int j=0;j<256;j++){
                    int bx=16*tx+(j&15),bz=16*tz+(j>>4);
                    int y=(int)height.invoke(c,surface,bx,bz);
                    Object p=pos.newInstance(bx,y,bz),state=block.invoke(c,p);
                    int col=terrainColor(state);
                    double shade=0.86+Math.max(-.10,Math.min(.10,(y-64)*.001))+
                        (j%16==0?0:Math.max(-.15,Math.min(.13,(y-prev)*.055)));
                    prev=y;
                    for(int k=0;k<3;k++)pixels[3*j+k]=(byte)Math.min(255,Math.round(((col>>(16-8*k))&255)*shade));
                }
            }
            long key=((long)tx<<32)^(tz&0xffffffffL);int hash=Arrays.hashCode(pixels);
            if(Objects.equals(v.hashes.put(key,hash),hash))return;
            v.offer("{\"kind\":\"tile\",\"dim\":"+q(v.dimension)+",\"x\":"+tx+",\"z\":"+tz+",\"rgb\":"+q(b64.encodeToString(pixels))+"}");
        }
    }
}
