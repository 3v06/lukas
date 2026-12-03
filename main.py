import os, re, io, asyncio, sqlite3, logging
from pathlib import Path
from urllib.parse import urlparse, parse_qs
import aiohttp
from dotenv import load_dotenv
import discord
from discord.ext import commands
from discord import app_commands
load_dotenv(override=True)
TOKEN=os.environ['DISCORD_TOKEN']; GUILD=int(os.environ['GUILD_ID']); OWNER=int(os.environ['OWNER_ID'])
def category(name):
    ext=Path(name).suffix.lower()
    if ext in '.png .jpg .jpeg .gif .webp .heic .svg .bmp .tiff'.split(): return 'pictures'
    if ext in '.mp4 .mov .mkv .webm .avi .wmv .m4v'.split(): return 'videos'
    return 'files'

def embed(title,description): return discord.Embed(title='LUKAS | '+title,description=description[:4000],color=0x5865F2)
intents=discord.Intents.default(); intents.message_content=True
bot=commands.Bot(command_prefix=commands.when_mentioned,intents=intents)
async def guard(i):
    if i.user.id==OWNER and i.guild_id==GUILD: return True
    await i.response.send_message('Access denied.',ephemeral=True); return False
bot.tree.interaction_check = guard
async def reply(i,title,body): await i.response.send_message(embed=embed(title,body),ephemeral=True,allowed_mentions=discord.AllowedMentions.none())
LAYOUT={'root-fils':['main','chat','pictures','videos','files','v1r0s3s','links','secret-data','bot-log']}
ROOT_LOCK = asyncio.Lock()
ROOT_IDS = {}

def category_key(name):
    return re.sub(r'[\s_\-]+', '', name.casefold())

def root_category(g, channels=None):
    pool = list(g.channels if channels is None else channels)
    matches = [c for c in pool if isinstance(c, discord.CategoryChannel)
               and category_key(c.name) == 'rootfils']
    configured = os.getenv('ROOT_CATEGORY_ID', '').strip()
    if configured:
        if not configured.isdecimal():
            raise ValueError('ROOT_CATEGORY_ID must be a Discord category ID')
        chosen = next((c for c in pool if isinstance(c, discord.CategoryChannel)
                       and c.id == int(configured)), None)
        if chosen is None:
            raise ValueError('ROOT_CATEGORY_ID not found; check .env')
        return chosen
    if not matches:
        return None
    # Prefer the existing category with the most expected vault channels.
    def score(c):
        names = {ch.name for ch in pool if getattr(ch, 'category_id', None) == c.id
                 and isinstance(ch, discord.TextChannel)}
        return (len(names & (set(LAYOUT['root-fils']) - {'chat'})), -c.id)
    return max(matches, key=score)

async def migrate_root(g):
    async with ROOT_LOCK:
        # Fetch authoritative channel state; gateway cache may lag after creation.
        channels = await g.fetch_channels()
        cat = root_category(g, channels)
        perms = await private_overwrites(g)
        if cat is None:
            cat = await g.create_category('root-fils', overwrites=perms)
            print('Created root-fils category')
        else:
            print(f'Reusing existing category: {cat.name} ({cat.id})')
        ROOT_IDS[g.id] = cat.id
        for name in LAYOUT['root-fils']:
            if name == 'chat':
                # Prefer the existing public community chat, wherever it lives.
                existing = [ch for ch in channels if isinstance(ch, discord.TextChannel) and ch.name == name]
                if existing:
                    continue
            else:
                existing = [ch for ch in channels if isinstance(ch, discord.TextChannel)
                            and ch.name == name and ch.category_id == cat.id]
                if existing:
                    continue
                # Do not duplicate a vault channel in another matching root category.
                other_roots = {c.id for c in channels if isinstance(c, discord.CategoryChannel)
                               and category_key(c.name) == 'rootfils'}
                if any(isinstance(ch, discord.TextChannel) and ch.name == name
                       and ch.category_id in other_roots for ch in channels):
                    logging.warning('Vault channel %s exists in another root category; move it manually to %s', name, cat.id)
                    continue
            channel_perms = dict(perms)
            if name == 'chat':
                channel_perms[g.default_role] = discord.PermissionOverwrite(view_channel=True, send_messages=True, read_message_history=True)
            ch = await g.create_text_channel(name, category=cat, overwrites=channel_perms)
            channels.append(ch)
        print('Root vault ready; existing channels and categories preserved')

@bot.tree.command(description='Create missing private vault categories and channels')
async def setup(i:discord.Interaction):
    await i.response.defer(ephemeral=True)
    await migrate_root(i.guild)
    await ensure_saved_youtube(i.guild)
    await i.followup.send('Vault checked. Existing vault channels and categories preserved.', ephemeral=True)

TYPES=['pictures','videos','files','links','w-youtube']
MENTIONS=discord.AllowedMentions.none()
def target(g,name):
    if name == 'youtube': name = 'w-youtube'
    cat=youtube_category(g) if name=='w-youtube' else (g.get_channel(ROOT_IDS.get(g.id, 0)) or root_category(g))
    ch=discord.utils.get(cat.text_channels,name=name) if cat else None
    if not ch: raise ValueError('Run /setup first: '+name)
    if ch.permissions_for(g.default_role).view_channel or any(o.view_channel is True and t.id not in (OWNER,g.me.id) for t,o in ch.overwrites.items()): raise ValueError('Channel is not private: '+name)
    return ch

def linktype(url):
    host=(urlparse(url).hostname or '').lower()
    return 'youtube' if host in ('youtube.com','youtu.be') or host.endswith('.youtube.com') else 'other-files'
def clean_name(name):
    return re.sub(r'[-_]+', ' ', Path(name).stem).strip()[:256] or 'File'

def file_card(name, size, tags=''):
    e=discord.Embed(title=clean_name(name),color=0x5865F2)
    if Path(name).suffix.lower() in ('.png','.jpg','.jpeg','.gif','.webp'):
        e.set_image(url='attachment://'+name)
    if tags: e.description=tags[:1000]
    return e

def youtube_id(url):
    p=urlparse(url); host=(p.hostname or '').lower(); parts=p.path.strip('/').split('/')
    v=parts[0] if host=='youtu.be' else (parse_qs(p.query).get('v',[''])[0] if p.path=='/watch' else parts[1] if len(parts)>1 and parts[0] in ('shorts','embed','live') else '')
    return v if re.fullmatch(r'[A-Za-z0-9_-]{11}',v) else None

async def link_card(url,title=''):
    vid=youtube_id(url) if linktype(url)=='youtube' else None
    if vid:
        canonical='https://www.youtube.com/watch?v='+vid
        if not title or title.startswith(('http://','https://')):
            try:
                async with aiohttp.ClientSession(timeout=aiohttp.ClientTimeout(total=8)) as session:
                    async with session.get('https://www.youtube.com/oembed',params={'url':canonical,'format':'json'}) as response:
                        if response.status==200: title=(await response.json()).get('title','')
            except (aiohttp.ClientError, asyncio.TimeoutError, ValueError): pass
        e=discord.Embed(title=(title if title and not title.startswith(('http://','https://')) else 'YouTube video')[:256],url=url,color=0xFF0033)
        e.set_image(url='https://i.ytimg.com/vi/'+vid+'/hqdefault.jpg')
        return e
    return discord.Embed(title=(title or urlparse(url).hostname or 'Website')[:256],url=url,color=0x5865F2)

async def post_file(g,a,origin=None,tags=''):
    ch=target(g,category(a.filename))
    if origin and origin.channel.id==ch.id: return origin
    if a.size>g.filesize_limit: raise ValueError('File exceeds Discord re-upload limit; original retained')
    f=await a.to_file()
    return await ch.send(embed=file_card(f.filename,a.size,tags),file=f,allowed_mentions=MENTIONS)
async def post_link(g,url,origin=None,title='',tags=''):
    if urlparse(url).scheme not in ('http','https') or not urlparse(url).hostname: raise ValueError('Invalid URL')
    ch=target(g,'links')
    if origin and origin.channel.id==ch.id: return origin
    e=await link_card(url,title)
    if tags: e.description=tags[:1000]
    return await ch.send(embed=e,allowed_mentions=MENTIONS)

@bot.tree.command(description='Clean old imported posts in place without deleting attachments')
async def clean_library(i:discord.Interaction,limit:app_commands.Range[int,1,100]=30):
    await i.response.defer(ephemeral=True)
    changed=failed=0
    for kind in TYPES:
        try: ch=target(i.guild,kind)
        except ValueError: continue
        async for m in ch.history(limit=limit):
            if m.author.id!=i.guild.me.id or not re.fullmatch(r'Legacy item #\d+',m.content): continue
            try:
                if m.attachments:
                    a=m.attachments[0]; e=file_card(a.filename,a.size)
                    if e.image.url: e.set_image(url=a.url)
                elif kind in ('w-youtube','links'):
                    old=m.embeds[0] if m.embeds else None
                    match=re.search(r'https?://[^\s<>]+', (old.description or '') if old else '')
                    if not match: continue
                    e=await link_card(match.group())
                else: continue
                e.set_footer(text=m.content.replace('Legacy item #','Archive ID: '))
                await m.edit(content=None,embed=e,allowed_mentions=MENTIONS)
                changed+=1
            except Exception: failed+=1
    await i.followup.send(f'Cleaned {changed} posts; {failed} failed. Original attachments retained.',ephemeral=True)
@bot.event
async def on_message(m):
    if m.author.bot or m.author.id!=OWNER or not m.guild or m.guild.id!=GUILD or not isinstance(m.channel,discord.TextChannel): return
    if not m.channel.category or (m.channel.category.id != ROOT_IDS.get(m.guild.id) and category_key(m.channel.category.name) != 'rootfils') or m.channel.name in ('secret-data','v1r0s3s','bot-log'): return
    try:
        for a in m.attachments: await post_file(m.guild,a,m)
        for url in dict.fromkeys(re.findall(r'https?://[^\s<>]+',m.content)): await post_link(m.guild,url,m)
    except Exception as e:
        await m.reply('Organization incomplete; original retained. '+str(e)[:300],mention_author=False,allowed_mentions=MENTIONS)
@bot.tree.command(description='Upload directly into the appropriate Discord channel')
async def upload(i:discord.Interaction,file:discord.Attachment,tags:str=''):
    await i.response.defer(ephemeral=True)
    m=await post_file(i.guild,file,tags=tags); await i.followup.send('Saved: '+m.jump_url,ephemeral=True)
@bot.tree.command(description='Save a website in Discord')
async def bookmark(i:discord.Interaction,url:str,title:str='',tags:str=''):
    await i.response.defer(ephemeral=True); m=await post_link(i.guild,url,title=title,tags=tags); await i.followup.send(m.jump_url,ephemeral=True)
async def scan(g,kinds,query=''):
    rows=[]; count=0; size=0
    for kind in kinds:
        try: ch=target(g,kind)
        except ValueError: continue
        async for m in ch.history(limit=200):
            if m.author.id not in (OWNER,g.me.id): continue
            names=', '.join(a.filename for a in m.attachments); content=m.content+' '+names+' '+ ' '.join((e.title or '')+' '+(e.description or '') for e in m.embeds)
            count+=len(m.attachments); size+=sum(a.size for a in m.attachments)
            if query.casefold() in content.casefold(): rows.append((m.created_at, f'[{discord.utils.escape_markdown((names or m.content or kind)[:80])}]({m.jump_url}) • #{kind}'))
    return '\n'.join(x[1] for x in sorted(rows,reverse=True)[:20]) or 'No matches.',count,size
async def browse(i,kinds,q=''):
    await i.response.defer(ephemeral=True); rows,_,_=await scan(i.guild,kinds,q); await i.followup.send(embed=embed('Library',rows),ephemeral=True)
@bot.tree.command(description='Search latest 200 messages per library channel')
async def search_library(i:discord.Interaction,query:str): await browse(i,TYPES,query)
@bot.tree.command(description='Browse recent files')
async def files(i:discord.Interaction): await browse(i,['files'])
@bot.tree.command(description='Browse recent media')
async def media(i:discord.Interaction): await browse(i,TYPES[:2])
@bot.tree.command(description='Browse saved links')
async def links(i:discord.Interaction): await browse(i,['w-youtube','links'])
@bot.tree.command(description='Show recent attachment statistics')
async def storage(i:discord.Interaction):
    await i.response.defer(ephemeral=True); _,n,b=await scan(i.guild,TYPES); await i.followup.send(f'{n} attachments, {b:,} bytes (latest 200 messages per channel).',ephemeral=True)
@bot.tree.command(description='Open Discord control center')
async def dashboard(i:discord.Interaction): await reply(i,'Control center','Discord-only storage. Use /files, /media, /links, /search_library, /storage and /help.')
@bot.tree.command(description='Import old local archives into Discord without deleting them')
async def import_legacy(i:discord.Interaction,after_id:int=0,limit:app_commands.Range[int,1,25]=10):
    await i.response.defer(ephemeral=True)
    root=Path(os.getenv('DATA_DIR','data')).resolve(); db=root/'vault.sqlite3'
    if not db.is_file(): return await i.followup.send('No legacy database found.',ephemeral=True)
    with sqlite3.connect(db.as_uri()+'?mode=ro',uri=True) as c:
        c.row_factory=sqlite3.Row; rows=c.execute('SELECT * FROM items WHERE id>? ORDER BY id LIMIT ?', (after_id,limit)).fetchall()
    results=[]
    for r in rows:
        try:
            kind=category(r['name']) if r['digest'] else 'links' if r['kind']=='link' else 'secret-data'
            ch=target(i.guild,kind); marker=f'Legacy item #{r["id"]}'
            existing=False
            async for m in ch.history(limit=None):
                if m.author.id==i.guild.me.id and (m.content.split('\n')[0]==marker or any(e.footer.text==marker.replace('Legacy item #','Archive ID: ') for e in m.embeds)): existing=True; break
            if existing: results.append(f'{r["id"]}: already imported'); continue
            if r['digest']:
                if not re.fullmatch('[a-f0-9]{64}',r['digest']): raise ValueError('Invalid digest')
                p=root/'blobs'/r['digest']
                if p.stat().st_size>i.guild.filesize_limit: raise ValueError('Too large for Discord')
                f=discord.File(p,filename=Path(r['name']).name); e=file_card(f.filename,p.stat().st_size); e.set_footer(text=marker.replace('Legacy item #','Archive ID: ')); await ch.send(embed=e,file=f,allowed_mentions=MENTIONS)
            else:
                e=await link_card(r['body'],r['name']) if r['kind']=='link' else embed(r['name'],r['body']+'\n'+r['tags']); e.set_footer(text=marker.replace('Legacy item #','Archive ID: ')); await ch.send(embed=e,allowed_mentions=MENTIONS)
            results.append(f'{r["id"]}: imported')
        except Exception as e: results.append(f'{r["id"]}: FAILED {type(e).__name__}: {str(e)[:80]}')
    await i.followup.send(('\n'.join(results) or 'No more items')+f'\nLast ID: {rows[-1]["id"] if rows else after_id}',ephemeral=True)
@bot.tree.command(description='Ask Gemini AI; your prompt is sent to Google')
async def ask(i:discord.Interaction,prompt:str):
    key=os.getenv('GEMINI_API_KEY','').strip()
    model=os.getenv('GEMINI_MODEL','gemini-3.1-flash-lite').strip()
    if not key or key=='YOUR_GEMINI_API_KEY':
        return await reply(i,'AI','Configure GEMINI_API_KEY in .env and restart.')
    await i.response.defer(ephemeral=True)
    try:
        from google import genai
        from google.genai import types
        async with genai.Client(api_key=key).aio as client:
            result=await asyncio.wait_for(client.models.generate_content(
                model=model,contents=prompt,
                config=types.GenerateContentConfig(max_output_tokens=2048)),timeout=60)
        answer=result.text or 'No text returned. Try rephrasing your question.'
        for start in range(0,len(answer),3900):
            await i.followup.send(embed=embed('Gemini AI',answer[start:start+3900]),ephemeral=True,allowed_mentions=MENTIONS)
    except Exception as exc:
        status=getattr(exc,'code',None)
        logging.warning('Gemini request failed: %s HTTP %s',type(exc).__name__,status)
        if isinstance(exc,ImportError): msg='Install Gemini SDK: python -m pip install -U google-genai'
        elif status==429: msg='Gemini free quota or rate limit reached. Wait and retry; no paid fallback is used.'
        elif status in (401,403): msg='Gemini key or project access denied. Check GEMINI_API_KEY and project permissions.'
        elif status==404: msg='Gemini model unavailable. Check GEMINI_MODEL in .env against Google AI Studio.'
        elif status==400: msg='Gemini rejected the request. Check your API key, model and prompt.'
        elif isinstance(exc,asyncio.TimeoutError): msg='Gemini timed out. Try again.'
        else: msg='Gemini connection or service error. Check PowerShell and try again.'
        await i.followup.send(embed=embed('AI request failed',msg),ephemeral=True,allowed_mentions=MENTIONS)
@bot.tree.command(description='Create a text channel')
async def channel_create(i:discord.Interaction,name:str):
    await i.guild.create_text_channel(name,overwrites={i.guild.default_role:discord.PermissionOverwrite(view_channel=False),i.user:discord.PermissionOverwrite(view_channel=True),i.guild.me:discord.PermissionOverwrite(view_channel=True)}); await reply(i,'Channel','Created')
@bot.tree.command(description='Create a role without privileged permissions')
async def role_create(i:discord.Interaction,name:str):
    await i.guild.create_role(name=name); await reply(i,'Role','Created')
@bot.tree.command(description='Deny everyone access to this channel')
async def lockdown(i:discord.Interaction):
    await i.channel.set_permissions(i.guild.default_role,view_channel=False,send_messages=False); await reply(i,'Security','Everyone denied; explicit role grants and administrators may retain access.')
@bot.tree.command(description='Delete recent messages; confirm explicitly')
async def purge(i:discord.Interaction,count:app_commands.Range[int,1,100],confirm:bool=False):
    if not confirm: return await reply(i,'Confirmation','Set confirm to true to delete messages.')
    await i.response.defer(ephemeral=True); deleted=await i.channel.purge(limit=count); await i.followup.send(f'Deleted {len(deleted)} messages.',ephemeral=True)
@bot.tree.command(description='Show settings')
async def settings(i:discord.Interaction): await reply(i,'Settings','Discord-only storage. Gemini AI configured: '+str(bool(os.getenv('GEMINI_API_KEY','').strip() not in ('','YOUR_GEMINI_API_KEY'))))
HELP_GROUPS = {
    'voice': ('🎙️','Voice AI','Speak and converse with LUKAS.',0x57F287,('speak','voice_ask','voice_chat','voice_chat_off','join','leave','stop','voice_language','voice_status')),
    'files': ('📁', 'File & Media', 'Upload, organize and browse your vault.', 0x3498DB, ('upload','bookmark','search_library','files','media','links','storage','clean_library','import_legacy')),
    'youtube': ('🔴', 'YouTube Management', 'Manage creators, subscriptions and regular video imports.', 0xED4245, ('add_youtuber','remove_youtuber','list_youtubers','youtube_setup','youtube_status','youtube_import','youtube_check')),
    'cpvp': ('⚔️', 'Crystal PvP & MCTiers', 'Manage ranked creators for #w-youtube.', 0x9B59B6, ('add_cpvper','remove_cpvper')),
    'admin': ('🛡️', 'Server Administration', 'Manage channels, roles and server security.', 0xF1C40F, ('setup','community_setup','channel_create','create_channel','remove_channel','role_create','lockdown','purge','cleanup_server')),
    'utility': ('🤖', 'AI & Utilities', 'AI assistant, settings and bot information.', 0x57F287, ('ask','dashboard','settings','help')),
}
def help_embed(section='home'):
    cmds = {c.name: c for c in bot.tree.get_commands()}
    if section == 'home':
        e = discord.Embed(title='⚡ LUKAS | Command Center', description='Choose a category below to explore commands.', color=0x5865F2)
        for emoji, title, desc, color, names in HELP_GROUPS.values():
            e.add_field(name=f'{emoji} {title} · {sum(n in cmds for n in names)}', value=desc, inline=False)
    else:
        emoji, title, desc, color, names = HELP_GROUPS[section]
        e = discord.Embed(title=f'{emoji} {title}', description=desc, color=color)
        for name in names:
            if name in cmds:
                e.add_field(name=f'/{name}', value=cmds[name].description, inline=False)
    e.set_footer(text=f'LUKAS v2.9.4 • Discord-only • {len(cmds)} commands')
    return e

class HelpMenu(discord.ui.View):
    def __init__(self, owner_id):
        super().__init__(timeout=600)
        self.owner_id = owner_id
        self.message = None
        options = [discord.SelectOption(label='Command Center', value='home', emoji='🏠', default=True)]
        for key, (emoji, title, desc, color, names) in HELP_GROUPS.items():
            options.append(discord.SelectOption(label=title, value=key, emoji=emoji, description=desc[:100]))
        self.menu = discord.ui.Select(placeholder='📂 Select a command category', options=options)
        self.menu.callback = self.select_category
        self.add_item(self.menu)
    async def interaction_check(self, interaction):
        if interaction.user.id == self.owner_id:
            return True
        await interaction.response.send_message('This menu belongs to another user.', ephemeral=True)
        return False
    async def select_category(self, interaction):
        section = self.menu.values[0]
        for option in self.menu.options:
            option.default = option.value == section
        await interaction.response.edit_message(embed=help_embed(section), view=self)
    async def on_timeout(self):
        self.menu.disabled = True
        if self.message:
            try:
                await self.message.edit(view=self)
            except discord.HTTPException:
                pass

@bot.tree.command(description='Open the categorized interactive command center')
async def help(i:discord.Interaction):
    view = HelpMenu(i.user.id)
    await i.response.send_message(embed=help_embed(), view=view, ephemeral=True, allowed_mentions=discord.AllowedMentions.none())
    view.message = await i.original_response()
@bot.tree.error
async def errors(i,error):
    logging.error('Command failed: %s',type(error).__name__)
    msg='Operation failed: '+str(getattr(error,'original',error))[:300]
    if i.response.is_done(): await i.followup.send(msg,ephemeral=True)
    else: await i.response.send_message(msg,ephemeral=True)
# YouTube tracker: durable state is stored in each Discord channel topic.
import xml.etree.ElementTree as ET
from discord.ext import tasks
TRACKERS={'wemmbu':'wemmbumc','parrotx2':'ParrotX2','k1rbe':'K1RBE','karutozzzht3':'KaruTozZzHT3','allyly':'real-allyly','flamefrags':'FlameFragsMC'}
TRACK_LOCK=asyncio.Lock()
def youtube_category(g):
    return next((c for c in g.categories if c.name.casefold() in ('youtube tracker','youtube')),None)
async def tracker_channels(g):
    cat=youtube_category(g)
    if cat is None: cat=await g.create_category('YOUTUBE TRACKER')
    result={}
    for name,handle in TRACKERS.items():
        ch=discord.utils.get(cat.text_channels,name=name)
        if ch is None: ch=await g.create_text_channel(name,category=cat,topic='YouTube: @'+handle)
        result[name]=ch
    return result

def youtube_api_key():
    key=os.getenv('YOUTUBE_API_KEY','').strip()
    return key if key and key != 'YOUR_YOUTUBE_API_KEY' else None

async def resolve_channel(session,handle):
    if youtube_api_key():
        result=await api_get(session,'channels',part='id',forHandle='@'+handle)
        if result.get('items'): return result['items'][0]['id']
        def extract_channel():
            import yt_dlp
            with yt_dlp.YoutubeDL({'extract_flat':True,'skip_download':True,'quiet':True,'cachedir':False,'playlistend':1}) as ydl:
                info=ydl.extract_info('https://www.youtube.com/@'+handle+'/videos',download=False)
            return (info or {}).get('channel_id') or (info or {}).get('id')
        cid=await asyncio.to_thread(extract_channel)
        if cid and re.fullmatch(r'UC[\w-]{22}',cid): return cid
        raise ValueError('YouTube handle not found: @'+handle)
    async with session.get('https://www.youtube.com/@'+handle,allow_redirects=True) as r:
        r.raise_for_status(); html=await r.text()
    for pattern in (r'<meta[^>]+itemprop="channelId"[^>]+content="(UC[\w-]{22})"',r'<link[^>]+rel="canonical"[^>]+href="https://www.youtube.com/channel/(UC[\w-]{22})"',r'"externalId":"(UC[\w-]{22})"'):
        m=re.search(pattern,html)
        if m: return m.group(1)
    raise ValueError('Could not resolve @'+handle+'; set YOUTUBE_'+handle.upper().replace('.','_')+'_ID in .env')

async def regular_video_ids(cid):
    # The channel Videos tab excludes Shorts; duration alone cannot identify Shorts.
    def extract():
        import yt_dlp
        options={'extract_flat':True,'skip_download':True,'quiet':True,
                 'no_warnings':True,'cachedir':False,'socket_timeout':25,
                 'ignoreerrors':False,'noplaylist':False}
        with yt_dlp.YoutubeDL(options) as ydl:
            info=ydl.extract_info('https://www.youtube.com/channel/'+cid+'/videos',download=False)
        if not info or 'entries' not in info:
            raise RuntimeError('Could not read Videos tab; no uploads posted')
        return {e['id'] for e in info['entries'] if e and re.fullmatch(r'[\w-]{11}',e.get('id',''))}
    return await asyncio.to_thread(extract)

async def tracker_check(g):
    async with TRACK_LOCK:
        cat=youtube_category(g)
        if cat is None: return
        async with aiohttp.ClientSession(timeout=aiohttp.ClientTimeout(total=25),headers={'User-Agent':'Mozilla/5.0'},max_field_size=65536,max_line_size=65536) as session:
            for name,handle in TRACKERS.items():
                ch=discord.utils.get(cat.text_channels,name=name)
                if ch is None:
                    logging.warning('YouTube tracker @%s: Discord channel missing',handle)
                    continue
                try:
                    state=re.search(r'LUKAS-YT:(UC[\w-]{22}):([\w-]{11})',ch.topic or '')
                    same_handle=(ch.topic or '').startswith(f'YouTube: @{handle} | ')
                    override=os.getenv('YOUTUBE_'+handle.upper().replace('.','_').replace('-','_')+'_ID')
                    cid=override or (state.group(1) if state and same_handle else await resolve_channel(session,handle))
                    if not re.fullmatch(r'UC[\w-]{22}',cid): raise ValueError('Invalid channel ID')
                    async with session.get('https://www.youtube.com/feeds/videos.xml',params={'channel_id':cid}) as r:
                        r.raise_for_status(); root=ET.fromstring(await r.text())
                    ns={'a':'http://www.w3.org/2005/Atom','yt':'http://www.youtube.com/xml/schemas/2015'}
                    entries=[(e.findtext('yt:videoId',namespaces=ns),e.findtext('a:title',namespaces=ns)) for e in root.findall('a:entry',ns)]
                    entries=[(v,t) for v,t in entries if v and re.fullmatch(r'[\w-]{11}',v)]
                    if not entries:
                        print(f'YouTube tracker @{handle}: feed empty')
                        continue
                    print(f'YouTube tracker @{handle}: feed checked ({len(entries)} entries)')
                    def topic(v): return f'YouTube: @{handle} | LUKAS-YT:{cid}:{v}'
                    if not state or state.group(1)!=cid or not same_handle:
                        await ch.edit(topic=topic(entries[0][0])); continue
                    last=state.group(2)
                    pending=[]
                    for v,t in entries:
                        if v==last: break
                        pending.append((v,t))
                    else:
                        logging.warning('Tracker @%s checkpoint outside feed; resetting without mass pings',handle)
                        await ch.edit(topic=topic(entries[0][0])); continue
                    if not pending: continue
                    regular=await regular_video_ids(cid)
                    for v,t in reversed(pending):
                        if v not in regular:
                            await ch.edit(topic=topic(v))
                            continue
                        url='https://www.youtube.com/watch?v='+v
                        # Recover if a previous send succeeded but topic update failed.
                        found=False
                        async for msg in ch.history(limit=None):
                            if msg.author.id==g.me.id and any(e.url==url for e in msg.embeds): found=True; break
                        if not found:
                            role=await access_role(g,name)
                            if not (role.mentionable or ch.permissions_for(g.me).mention_everyone): raise ValueError('Enable Mention Everyone permission for Lukas in this channel')
                            e=discord.Embed(title=(t or 'New video')[:256],url=url,color=0xFF0033,description='New upload by '+handle)
                            e.set_image(url='https://i.ytimg.com/vi/'+v+'/hqdefault.jpg')
                            view=discord.ui.View(); view.add_item(discord.ui.Button(label='Watch on YouTube',url=url))
                            await ch.send(role.mention+' '+discord.utils.escape_markdown(handle)+' uploaded a new video!\n'+url,embed=e,view=view,allowed_mentions=discord.AllowedMentions(everyone=False,users=False,roles=[role],replied_user=False))
                        await ch.edit(topic=topic(v))
                except Exception as exc: logging.warning('YouTube tracker @%s: %s',handle, f'HTTP {exc.status}' if isinstance(exc,aiohttp.ClientResponseError) else str(exc) if isinstance(exc,(ValueError,RuntimeError)) else type(exc).__name__)

@tasks.loop(minutes=5)
async def youtube_poll():
    g=bot.get_guild(GUILD)
    if g:
        await tracker_check(g)
        await pvp_check(g)

@bot.tree.command(description='Create YouTube tracker channels and initialize upload monitoring')
async def youtube_setup(i:discord.Interaction):
    await i.response.defer(ephemeral=True)
    channels=await tracker_channels(i.guild)
    await tracker_check(i.guild)
    await i.followup.send('\n'.join(f'{ch.mention}: '+('initialized' if 'LUKAS-YT:' in (ch.topic or '') else 'not initialized; check terminal') for ch in channels.values()),ephemeral=True)

@bot.tree.command(description='Check YouTube tracker status and permissions')
async def youtube_status(i:discord.Interaction):
    cat=youtube_category(i.guild)
    if not cat: return await reply(i,'YouTube','Run /youtube_setup first.')
    lines=[]
    for name,handle in TRACKERS.items():
        ch=discord.utils.get(cat.text_channels,name=name)
        lines.append(f'@{handle}: '+('initialized' if ch and (ch.topic or '').startswith(f'YouTube: @{handle} | LUKAS-YT:') else 'not initialized')+(' | ping enabled' if ch and ch.permissions_for(i.guild.me).mention_everyone else ' | ping unavailable'))
    await reply(i,'YouTube','\n'.join(lines))


# Community permissions and persistent Discord-only panels.
EMOJIS={'wemmbu':'🐉','parrotx2':'🦜','k1rbe':'⭐','karutozzzht3':'⚡','allyly':'💎','flamefrags':'🔥'}
COMMUNITY_LOCK=asyncio.Lock()
PANEL='LUKAS-ACCESS-V1'
async def owner_member(g):
    return g.get_member(OWNER) or await g.fetch_member(OWNER)
async def private_overwrites(g):
    return {g.default_role:discord.PermissionOverwrite(view_channel=False),g.me:discord.PermissionOverwrite(view_channel=True,send_messages=True,read_message_history=True),await owner_member(g):discord.PermissionOverwrite(view_channel=True,send_messages=True,read_message_history=True)}
async def community_channel(g,cat,name,perms):
    ch=discord.utils.get(cat.text_channels,name=name)
    if ch: await ch.edit(overwrites=perms)
    else: ch=await g.create_text_channel(name,category=cat,overwrites=perms)
    return ch
async def access_role(g,name):
    role=discord.utils.get(g.roles,name='LUKAS Access: '+name)
    if role is None: role=await g.create_role(name='LUKAS Access: '+name,permissions=discord.Permissions.none())
    if role.managed or role.permissions.value or role>=g.me.top_role: raise ValueError('Unsafe or unmanageable access role: '+name)
    return role
async def secure_trackers(g):
    cat=youtube_category(g)
    base=await private_overwrites(g)
    if cat is None: cat=await g.create_category('YOUTUBE TRACKER',overwrites=base)
    else: await cat.edit(overwrites=base)
    result={}
    for name in TRACKERS:
        role=await access_role(g,name)
        perms=dict(base); perms[role]=discord.PermissionOverwrite(view_channel=True,read_message_history=True,send_messages=False)
        perms[g.me].mention_everyone=True
        result[name]=await community_channel(g,cat,name,perms)
    return result
tracker_channels=secure_trackers

class TicketOpen(discord.ui.View):
    def __init__(self): super().__init__(timeout=None)
    @discord.ui.button(label='Create Ticket',style=discord.ButtonStyle.primary,custom_id='lukas:ticket:open:v1',emoji='🎫')
    async def open_ticket(self,i,button):
        if i.guild_id!=GUILD: return await i.response.send_message('Unavailable.',ephemeral=True)
        await i.response.defer(ephemeral=True)
        async with COMMUNITY_LOCK:
            g=i.guild; cat=discord.utils.get(g.categories,name='SUPPORT TICKETS')
            if not cat: return await i.followup.send('Support is not configured.',ephemeral=True)
            marker=f'LUKAS-TICKET:{i.user.id}'
            existing=discord.utils.get(cat.text_channels,topic=marker)
            if existing: return await i.followup.send('Your ticket: '+existing.mention,ephemeral=True)
            perms=await private_overwrites(g); perms[i.user]=discord.PermissionOverwrite(view_channel=True,send_messages=True,read_message_history=True,attach_files=True)
            ch=await g.create_text_channel('ticket-'+str(i.user.id),category=cat,topic=marker,overwrites=perms)
            await ch.send(embed=embed('Support Ticket','Describe your issue here. Only you and the owner have access (administrators can bypass restrictions).'),view=TicketClose(),allowed_mentions=MENTIONS)
            await i.followup.send('Ticket created: '+ch.mention,ephemeral=True)
class TicketClose(discord.ui.View):
    def __init__(self): super().__init__(timeout=None)
    @discord.ui.button(label='Close Ticket',style=discord.ButtonStyle.danger,custom_id='lukas:ticket:close:v1')
    async def close_ticket(self,i,button):
        ch=i.channel
        if i.guild_id!=GUILD or not isinstance(ch,discord.TextChannel) or not ch.category or ch.category.name!='SUPPORT TICKETS' or not re.fullmatch(r'LUKAS-TICKET:\d+',ch.topic or '') or (i.user.id!=OWNER and ch.topic!=f'LUKAS-TICKET:{i.user.id}'):
            return await i.response.send_message('Access denied.',ephemeral=True)
        await i.response.defer(ephemeral=True)
        # Archive instead of deleting the conversation.
        await ch.edit(name='closed-'+str(ch.id),topic='CLOSED-'+ch.topic,overwrites=await private_overwrites(i.guild))
        await i.followup.send('Ticket closed and archived for the owner.',ephemeral=True)

@bot.tree.command(description='Secure vault and configure reaction access and support')
async def community_setup(i:discord.Interaction):
    await i.response.defer(ephemeral=True)
    g=i.guild
    async with COMMUNITY_LOCK:
        base=await private_overwrites(g)
        for name in LAYOUT:
            cat=g.get_channel(ROOT_IDS.get(g.id, 0)) or root_category(g)
            if cat:
                await cat.edit(overwrites=base)
                for ch in cat.channels:
                    perms=dict(base)
                    if ch.name=='chat': perms[g.default_role]=discord.PermissionOverwrite(view_channel=True,send_messages=True,read_message_history=True)
                    await ch.edit(overwrites=perms)
        await secure_trackers(g)
        public=dict(base); public[g.default_role]=discord.PermissionOverwrite(view_channel=True,read_message_history=True,send_messages=False,add_reactions=False)
        cat=discord.utils.get(g.categories,name='COMMUNITY')
        if not cat: cat=await g.create_category('COMMUNITY',overwrites=public)
        else: await cat.edit(overwrites=public)
        access=await community_channel(g,cat,'channel-access',public)
        support=await community_channel(g,cat,'support',public)
        tickets=discord.utils.get(g.categories,name='SUPPORT TICKETS')
        if not tickets: await g.create_category('SUPPORT TICKETS',overwrites=base)
        else: await tickets.edit(overwrites=base)
        panel=None
        async for m in access.history(limit=100):
            if m.author.id==g.me.id and any(e.footer.text==PANEL for e in m.embeds): panel=m; break
        e=embed('Channel Access','React to unlock a YouTube channel. Remove your reaction to leave.\n\n'+'\n'.join(f'{emoji} — {name}' for name,emoji in EMOJIS.items())); e.set_footer(text=PANEL)
        if panel: await panel.edit(embed=e)
        else: panel=await access.send(embed=e,allowed_mentions=MENTIONS)
        for reaction in panel.reactions:
            if str(reaction.emoji) not in EMOJIS.values(): await panel.clear_reaction(reaction.emoji)
        for emoji in EMOJIS.values(): await panel.add_reaction(emoji)
        await access.edit(topic=f'{PANEL}:{panel.id}')
        existing=None
        async for m in support.history(limit=100):
            if m.author.id==g.me.id and any(e.footer.text=='LUKAS-SUPPORT-V1' for e in m.embeds): existing=m; break
        e=embed('Support Center','Open a private ticket to contact the server owner.'); e.set_footer(text='LUKAS-SUPPORT-V1')
        if existing: await existing.edit(embed=e,view=TicketOpen())
        else: await support.send(embed=e,view=TicketOpen(),allowed_mentions=MENTIONS)
    await i.followup.send('Community configured. Review all other channels and administrator roles before inviting members.',ephemeral=True)

async def reaction_access(payload,add):
    if payload.guild_id!=GUILD or payload.user_id==bot.user.id: return
    g=bot.get_guild(GUILD); ch=g.get_channel(payload.channel_id) if g else None
    if not isinstance(ch,discord.TextChannel) or ch.name!='channel-access' or not ch.category or ch.category.name!='COMMUNITY' or ch.topic!=f'{PANEL}:{payload.message_id}': return
    name=next((n for n,e in EMOJIS.items() if e==str(payload.emoji)),None)
    if not name: return
    try:
        member=getattr(payload,'member',None) or await g.fetch_member(payload.user_id)
        if member.bot: return
        role=discord.utils.get(g.roles,name='LUKAS Access: '+name)
        if not role or role.permissions.value or role.managed or role>=g.me.top_role: return
        if add: await member.add_roles(role,reason='LUKAS reaction access')
        else: await member.remove_roles(role,reason='LUKAS reaction removed')
    except discord.HTTPException: logging.exception('Reaction access failed')
@bot.event
async def on_raw_reaction_add(payload): await reaction_access(payload,True)
@bot.event
async def on_raw_reaction_remove(payload): await reaction_access(payload,False)

@bot.tree.command(description='Create a private text channel')
async def create_channel(i:discord.Interaction,name:str,category:discord.CategoryChannel=None):
    await i.response.defer(ephemeral=True)
    ch=await i.guild.create_text_channel(name,category=category,overwrites=await private_overwrites(i.guild))
    await i.followup.send('Created '+ch.mention,ephemeral=True)
@bot.tree.command(description='Permanently remove a text channel; explicit confirmation required')
async def remove_channel(i:discord.Interaction,channel:discord.TextChannel,confirm:bool=False):
    if not confirm: return await reply(i,'Confirmation','This permanently deletes the channel and its messages. Set confirm to True to proceed.')
    await i.response.defer(ephemeral=True)
    name=channel.name; await channel.delete(reason='Owner confirmed removal')
    await i.followup.send('Removed #'+name,ephemeral=True)



async def ensure_saved_youtube(g):
    base=await private_overwrites(g)
    cat=youtube_category(g)
    if cat is None: cat=await g.create_category('YOUTUBE TRACKER',overwrites=base)
    old=discord.utils.get(g.categories,name='LINK LIBRARY')
    legacy=discord.utils.get(old.text_channels,name='youtube') if old else None
    saved=discord.utils.get(cat.text_channels,name='w-youtube')
    if legacy and saved: raise ValueError('Both saved YouTube channels exist; resolve manually before cleanup.')
    if legacy:
        await legacy.edit(name='w-youtube',category=cat,overwrites=base,sync_permissions=False,reason='Preserve saved YouTube messages')
    elif saved: await saved.edit(overwrites=base)
    else: await g.create_text_channel('w-youtube',category=cat,overwrites=base)
    return 0

@bot.tree.command(description='Remove obsolete categories and their channels; preview first')
async def cleanup_server(i:discord.Interaction,confirm:bool=False):
    await i.response.defer(ephemeral=True)
    g=i.guild
    names=('SYSTEM','PERSONAL SPACE','LINK LIBRARY')
    async with COMMUNITY_LOCK:
        cats=[c for c in g.categories if c.name in names]
        plan=[c.name+': '+', '.join('#'+ch.name for ch in c.channels if not (c.name=='LINK LIBRARY' and ch.name=='youtube' and isinstance(ch,discord.TextChannel))) for c in cats]
        if not confirm:
            return await i.followup.send(('Will permanently delete:\n'+'\n'.join(plan) if plan else 'No obsolete categories found.')+'\nSaved #youtube will be preserved. Run /cleanup_server confirm:True to proceed.',ephemeral=True,allowed_mentions=MENTIONS)
        await ensure_saved_youtube(g)
        removed=[]
        for cat in cats:
            # Fetch current channels rather than relying on gateway cache after move.
            channels=await g.fetch_channels()
            for ch in channels:
                if getattr(ch,'category_id',None)!=cat.id: continue
                if cat.name=='LINK LIBRARY' and ch.name=='youtube':
                    raise ValueError('Saved YouTube channel still in old category; cleanup stopped.')
                await ch.delete(reason='Owner confirmed obsolete category cleanup')
                removed.append(ch.name)
            await cat.delete(reason='Owner confirmed obsolete category cleanup')
        await i.followup.send(f'Cleanup complete: {len(removed)} channels deleted. Saved YouTube channel preserved as #w-youtube.',ephemeral=True)


ARCHIVE_NAMES=('wemmbu','allyly','karutozzzht3','flamefrags','parrotx2','k1rbe')
ARCHIVE_TASK=None
async def api_get(session,resource,**params):
    params['key']=youtube_api_key()
    if not params['key']: raise RuntimeError('Set a real YouTube Data API key')
    async with session.get('https://www.googleapis.com/youtube/v3/'+resource,params=params) as r:
        if r.status!=200: raise RuntimeError(f'YouTube API HTTP {r.status}')
        return await r.json()
async def archive_creator(g,name,session):
    handle=TRACKERS[name]; cat=youtube_category(g)
    ch=discord.utils.get(cat.text_channels,name=name) if cat else None
    if not ch: raise RuntimeError('Run /community_setup first')
    override=os.getenv('YOUTUBE_'+handle.upper().replace('.','_').replace('-','_')+'_ID')
    cid=override or await resolve_channel(session,handle)
    result=await api_get(session,'channels',part='contentDetails',id=cid)
    if not result.get('items'): raise RuntimeError('Channel not found: @'+handle)
    playlist=result['items'][0]['contentDetails']['relatedPlaylists']['uploads']
    cid=result['items'][0]['id']
    regular=await regular_video_ids(cid)
    entries=[]; token=None
    while True:
        args=dict(part='snippet,contentDetails',playlistId=playlist,maxResults=50)
        if token: args['pageToken']=token
        page=await api_get(session,'playlistItems',**args)
        for item in page.get('items',[]):
            sn=item['snippet']; v=item.get('contentDetails',{}).get('videoId','')
            if v in regular and re.fullmatch(r'[\w-]{11}',v) and sn.get('title') not in ('Private video','Deleted video'):
                entries.append((v,sn.get('title','Video')))
        token=page.get('nextPageToken')
        if not token: break
    seen=set()
    async for msg in ch.history(limit=None):
        for url in [e.url for e in msg.embeds if e.url]+re.findall(r'https?://[^\s<>]+',msg.content):
            v=youtube_id(url)
            if v: seen.add(v)
    count=0
    for v,title in reversed(entries):
        if v in seen: continue
        url='https://www.youtube.com/watch?v='+v
        e=discord.Embed(title=title[:256],url=url,color=0xFF0033)
        e.set_image(url='https://i.ytimg.com/vi/'+v+'/hqdefault.jpg')
        view=discord.ui.View(); view.add_item(discord.ui.Button(label='Watch on YouTube',url=url))
        await ch.send(embed=e,view=view,allowed_mentions=MENTIONS)
        seen.add(v); count+=1
        await asyncio.sleep(0.5)
    return count
async def archive_job(g):
    async with aiohttp.ClientSession(timeout=aiohttp.ClientTimeout(total=40)) as session:
        for name in tuple(TRACKERS):
            try:
                async with TRACK_LOCK:
                    count=await archive_creator(g,name,session)
                print(f'YouTube archive {name}: {count} new links')
            except Exception as exc:
                logging.warning('Archive %s failed: %s',name,str(exc) if isinstance(exc,(ValueError,RuntimeError)) else type(exc).__name__)
@bot.tree.command(description='Import public upload history for all tracked creators without pings')
async def youtube_import(i:discord.Interaction):
    global ARCHIVE_TASK
    if not youtube_api_key(): return await reply(i,'YouTube archive','Set YOUTUBE_API_KEY in .env and restart first.')
    if ARCHIVE_TASK and not ARCHIVE_TASK.done(): return await reply(i,'YouTube archive','Import already running.')
    await i.response.send_message('Archive import started. Progress is printed in PowerShell. No historical role pings.',ephemeral=True)
    ARCHIVE_TASK=asyncio.create_task(archive_job(i.guild))

STARTUP_LOCK = asyncio.Lock()
@bot.event
async def on_ready():
    async with STARTUP_LOCK:
        if not getattr(bot, 'community_views_registered', False):
            bot.add_view(TicketOpen()); bot.add_view(TicketClose()); bot.community_views_registered=True
        if not getattr(bot, 'startup_complete', False):
            guild=bot.get_guild(GUILD)
            if guild is None:
                logging.warning('Configured guild unavailable; startup deferred')
                return
            g=discord.Object(id=GUILD)
            bot.tree.copy_global_to(guild=g); await bot.tree.sync(guild=g)
            # Startup only discovers the existing vault; never creates it.
            try:
                cat = root_category(guild, await guild.fetch_channels())
                if cat is not None:
                    ROOT_IDS[guild.id] = cat.id
                    print(f'Using existing vault: {cat.name} ({cat.id})')
                else:
                    logging.warning('Vault not found; use /setup manually if needed')
            except (discord.HTTPException, ValueError) as exc:
                logging.warning('Vault lookup failed: %s', exc)
            await load_config(guild)
            await secure_trackers(guild)
            await refresh_access(guild)
            bot.startup_complete=True
        print('LUKAS v2.9.4 Discord-only online',bot.user)
        if not youtube_poll.is_running(): youtube_poll.start()
        if not voice_watch.is_running(): voice_watch.start()


# Dynamic registry stored in a private Discord channel topic; no disk writes.
import json
PVP={}
CONFIG_NAME='lukas-youtube-config'
EXTRA_EMOJIS=list('🍀🌙☀️') if False else ['🎮','🍀','🌙','☀️','🎯','🎵','🦊','🐺','🐱','🐼','🦁','🐸','🦋','🌊']
async def config_channel(g):
    cat=youtube_category(g)
    if not cat: cat=await g.create_category('Youtube',overwrites=await private_overwrites(g))
    ch=discord.utils.get(cat.text_channels,name=CONFIG_NAME)
    if not ch: ch=await g.create_text_channel(CONFIG_NAME,category=cat,overwrites=await private_overwrites(g))
    return ch
async def load_config(g):
    ch=await config_channel(g)
    if ch.topic:
        data=json.loads(ch.topic)
        TRACKERS.clear(); TRACKERS.update(data['trackers'])
        EMOJIS.clear(); EMOJIS.update(data['emojis'])
        PVP.clear(); PVP.update(data.get('pvp',{}))
    else: await save_config(g,ch)
async def save_config(g,ch=None):
    ch=ch or await config_channel(g)
    data=json.dumps(dict(trackers=TRACKERS,emojis=EMOJIS,pvp=PVP),ensure_ascii=False,separators=(',',':'))
    if len(data.encode('utf-16-le'))//2>1024: raise ValueError('Discord registry is full; remove an entry first')
    await ch.edit(topic=data)
async def retire_ixlol(g):
    cat=youtube_category(g)
    ch=discord.utils.get(cat.text_channels,name='ixlol') if cat else None
    if ch: await ch.delete(reason='Owner requested removal of ixlol')
    role=discord.utils.get(g.roles,name='LUKAS Access: ixlol')
    if role and not role.managed and not role.permissions.value and role<g.me.top_role: await role.delete(reason='Retired ixlol subscription')
async def refresh_access(g):
    cat=discord.utils.get(g.categories,name='COMMUNITY')
    ch=discord.utils.get(cat.text_channels,name='channel-access') if cat else None
    if not ch: return
    async for m in ch.history(limit=100):
        if m.author.id==g.me.id and any(e.footer.text==PANEL for e in m.embeds):
            e=embed('Channel Access','React to unlock a YouTube channel. Remove your reaction to leave.\n\n'+'\n'.join(f'{emoji} — {name}' for name,emoji in EMOJIS.items())); e.set_footer(text=PANEL)
            await m.edit(embed=e)
            for r in m.reactions:
                if str(r.emoji) not in EMOJIS.values(): await m.clear_reaction(r.emoji)
            for emoji in EMOJIS.values(): await m.add_reaction(emoji)
            return

def normalize_handle(handle):
    handle=handle.strip().lstrip('@')
    if not re.fullmatch(r'[A-Za-z0-9_.-]{3,30}',handle): raise ValueError('Enter a valid YouTube handle')
    return handle
@bot.tree.command(description='Add a YouTube creator and subscription channel')
async def add_youtuber(i:discord.Interaction,handle:str):
    await i.response.defer(ephemeral=True)
    handle=normalize_handle(handle); name=re.sub(r'[^a-z0-9-]','-',handle.lower())
    async with TRACK_LOCK:
        if name in TRACKERS or name in ('w-youtube',CONFIG_NAME,'ixlol') or any(h.casefold()==handle.casefold() for h in TRACKERS.values()): raise ValueError('Already tracked or reserved name')
        async with aiohttp.ClientSession() as session: await resolve_channel(session,handle)
        emoji=next((e for e in EXTRA_EMOJIS if e not in EMOJIS.values()),None)
        if not emoji: raise ValueError('No unused reaction emoji available')
        TRACKERS[name]=handle; EMOJIS[name]=emoji
        try: await save_config(i.guild)
        except Exception:
            TRACKERS.pop(name); EMOJIS.pop(name); raise
        await secure_trackers(i.guild); await refresh_access(i.guild)
    await i.followup.send('Added @'+handle+'; importing regular videos without pings.',ephemeral=True)
    try:
        async with TRACK_LOCK:
            async with aiohttp.ClientSession(timeout=aiohttp.ClientTimeout(total=40)) as session:
                count=await archive_creator(i.guild,name,session)
        await i.followup.send(f'Imported {count} regular videos.',ephemeral=True)
    except Exception as exc:
        logging.warning('Archive %s failed: %s',name,type(exc).__name__)
        await i.followup.send('Creator added; archive failed. Retry /youtube_import.',ephemeral=True)
@bot.tree.command(description='Stop tracking a creator; optionally delete their channel')
async def remove_youtuber(i:discord.Interaction,handle:str,delete_channel:bool=False):
    await i.response.defer(ephemeral=True)
    handle=normalize_handle(handle)
    async with TRACK_LOCK:
        name=next((n for n,h in TRACKERS.items() if handle.casefold() in (n.casefold(),h.casefold())),None)
        if not name: raise ValueError('Creator not tracked')
        old=TRACKERS.pop(name); emoji=EMOJIS.pop(name)
        try: await save_config(i.guild)
        except Exception:
            TRACKERS[name]=old; EMOJIS[name]=emoji; raise
        cat=youtube_category(i.guild); ch=discord.utils.get(cat.text_channels,name=name) if cat else None
        if ch:
            if delete_channel: await ch.delete(reason='Owner requested creator removal')
            else: await ch.edit(overwrites=await private_overwrites(i.guild))
        role=discord.utils.get(i.guild.roles,name='LUKAS Access: '+name)
        if role and not role.managed and not role.permissions.value and role<i.guild.me.top_role: await role.delete()
        await refresh_access(i.guild)
    await i.followup.send('Removed @'+old,ephemeral=True)
@bot.tree.command(description='List tracked YouTube and Crystal PvP creators')
async def list_youtubers(i:discord.Interaction):
    await reply(i,'Creators','\n'.join('@'+h for h in TRACKERS.values())+'\nCrystal PvP: '+', '.join('@'+h for h in PVP))
@bot.tree.command(description='Check all trackers now')
async def youtube_check(i:discord.Interaction):
    await i.response.send_message('Check started; see PowerShell for errors.',ephemeral=True)
    await tracker_check(i.guild); await pvp_check(i.guild)
@bot.tree.command(description='Register a Crystal PvP player using their Minecraft username')
async def add_cpvper(i:discord.Interaction,handle:str,minecraft_name:str):
    await i.response.defer(ephemeral=True)
    handle=normalize_handle(handle)
    if not re.fullmatch(r'[A-Za-z0-9_]{1,16}',minecraft_name): raise ValueError('Invalid Minecraft username')
    async with aiohttp.ClientSession(timeout=aiohttp.ClientTimeout(total=20)) as session:
        tier=await mc_tier(session,minecraft_name)
    if not tier: return await i.followup.send('No eligible active Crystal PvP rank found.',ephemeral=True)
    async with TRACK_LOCK:
        if any(h.casefold()==handle.casefold() for h in PVP): raise ValueError('Already registered')
        async with aiohttp.ClientSession() as session: cid=await resolve_channel(session,handle)
        PVP[handle]=[tier,cid,'',minecraft_name]
        try: await save_config(i.guild)
        except Exception: PVP.pop(handle); raise
    await i.followup.send('Registered @'+handle+'; first check initializes silently.',ephemeral=True)
@bot.tree.command(description='Remove a creator from the Crystal PvP feed')
async def remove_cpvper(i:discord.Interaction,handle:str):
    await i.response.defer(ephemeral=True)
    async with TRACK_LOCK:
        h=next((h for h in PVP if h.casefold()==normalize_handle(handle).casefold()),None)
        if not h: raise ValueError('Not registered')
        old=PVP.pop(h)
        try: await save_config(i.guild)
        except Exception: PVP[h]=old; raise
    await i.followup.send('Removed @'+h,ephemeral=True)
async def mc_tier(session,name):
    async with session.get('https://mctiers.net/api/v2/profile/by-name/'+name) as r:
        if r.status==404: return None
        r.raise_for_status(); data=await r.json()
    rank=data.get('rankings',{}).get('vanilla',{})
    if rank.get('retired') is not False: return None
    tier,pos=rank.get('tier'),rank.get('pos')
    if (tier,pos) not in ((1,0),(1,1),(2,0),(2,1),(3,0)): return None
    return ('HT' if pos==0 else 'LT')+str(tier)

async def pvp_check(g):
    async with TRACK_LOCK:
        if not PVP: return
        cat=youtube_category(g); ch=discord.utils.get(cat.text_channels,name='w-youtube') if cat else None
        if not ch: return
        async with aiohttp.ClientSession(timeout=aiohttp.ClientTimeout(total=30)) as session:
            for handle,record in PVP.items():
                try:
                    if len(record)!=4:
                        logging.warning('PvP @%s requires re-registration with Minecraft username',handle); continue
                    tier,cid,last,mc_name=record
                    tier=await mc_tier(session,mc_name)
                    if not tier: continue
                    record[0]=tier
                    async with session.get('https://www.youtube.com/feeds/videos.xml',params={'channel_id':cid}) as r:
                        r.raise_for_status(); root=ET.fromstring(await r.text())
                    ns={'a':'http://www.w3.org/2005/Atom','yt':'http://www.youtube.com/xml/schemas/2015'}
                    entries=[(e.findtext('yt:videoId',namespaces=ns),e.findtext('a:title',namespaces=ns)) for e in root.findall('a:entry',ns)]
                    entries=[(v,t) for v,t in entries if v and re.fullmatch(r'[\w-]{11}',v)]
                    if not entries: continue
                    if not last or last not in [v for v,t in entries]:
                        record[2]=entries[0][0]; await save_config(g); continue
                    pending=entries[:[v for v,t in entries].index(last)]
                    if not pending: continue
                    regular=await regular_video_ids(cid)
                    for v,t in reversed(pending):
                        if v in regular and re.search(r'crystal|\bcpvp\b|\bht[1-5]\b|\blt[1-5]\b',t or '',re.I):
                            url='https://www.youtube.com/watch?v='+v
                            found=False
                            async for m in ch.history(limit=None):
                                if m.author.id==g.me.id and any(e.url==url for e in m.embeds): found=True; break
                            if not found:
                                e=discord.Embed(title=(t or 'New video')[:256],url=url,description=f'@{handle} | Crystal PvP {tier}',color=0xFF0033); e.set_image(url='https://i.ytimg.com/vi/'+v+'/hqdefault.jpg')
                                await ch.send(f'<@{OWNER}> New Crystal PvP creator upload!\n'+url,embed=e,allowed_mentions=discord.AllowedMentions(users=[discord.Object(id=OWNER)],roles=False,everyone=False))
                        record[2]=v; await save_config(g)
                except Exception as exc: logging.warning('PvP tracker @%s: %s',handle,type(exc).__name__)
# Voice channels are separate from the private file vault.
@tasks.loop(seconds=30)
async def voice_watch():
    g=bot.get_guild(GUILD)
    if not g: return
    try:
        cat=discord.utils.get(g.categories,name='VOICE CHANNELS')
        if not cat: cat=await g.create_category('VOICE CHANNELS')
        for name in ('VC1','VC2','VC3','BOT.VC'):
            ch=discord.utils.get(cat.voice_channels,name=name)
            if not ch:
                perms=None
                if name=='BOT.VC':
                    perms={g.default_role:discord.PermissionOverwrite(view_channel=True,connect=False),g.me:discord.PermissionOverwrite(view_channel=True,connect=True),await owner_member(g):discord.PermissionOverwrite(view_channel=True,connect=True)}
                ch=await g.create_voice_channel(name,category=cat,**({"overwrites":perms} if perms is not None else {}))
            if name=='BOT.VC': dest=ch
        vc=g.voice_client
        if vc and not vc.is_connected():
            await vc.disconnect(force=True); vc=None
        if not vc:
            await dest.connect(timeout=20,reconnect=True,self_mute=False,self_deaf=True)
            print('LUKAS joined BOT.VC')
        elif vc.channel.id!=dest.id and not VOICE_AWAY: await vc.move_to(dest)
    except Exception as exc:
        logging.exception('Voice connection failed')

# Voice assistant: owner-only, opt-in microphone capture, RAM audio buffers.
import shutil, time, threading
def ffmpeg_path():
    configured=os.getenv('FFMPEG_PATH','').strip().strip('"')
    if configured and Path(configured).is_file(): return configured
    found=shutil.which('ffmpeg')
    if found: return found
    if os.name=='nt':
        import winreg
        for hive,key in ((winreg.HKEY_CURRENT_USER,r'Environment'),(winreg.HKEY_LOCAL_MACHINE,r'SYSTEM\CurrentControlSet\Control\Session Manager\Environment')):
            try:
                with winreg.OpenKey(hive,key) as k:
                    path=winreg.QueryValueEx(k,'Path')[0]
                found=shutil.which('ffmpeg',path=os.path.expandvars(path))
                if found: return found
            except OSError: pass
        root=Path(os.getenv('LOCALAPPDATA',''))/'Microsoft'/'WinGet'
        for candidate in (root/'Links'/'ffmpeg.exe',):
            if candidate.is_file(): return str(candidate)
        for candidate in (root/'Packages').glob('Gyan.FFmpeg*/**/ffmpeg.exe'):
            if candidate.is_file(): return str(candidate)
    return None

VOICE_AWAY=False
VOICE_LANG='en'
VOICE_TASK=None
VOICE_LOCK=asyncio.Lock()
WHISPER=None

async def voice_answer(prompt):
    from google import genai
    from google.genai import types
    client=genai.Client(api_key=os.environ['GEMINI_API_KEY'])
    async with client.aio as api:
        res=await asyncio.wait_for(api.models.generate_content(model=os.getenv('GEMINI_MODEL','gemini-3.1-flash-lite'),contents=prompt,config=types.GenerateContentConfig(system_instruction='Respond conversationally in the user language, in at most three short sentences, without markdown.',max_output_tokens=400)),45)
    return res.text or 'No answer returned.'

async def say(vc,text):
    import edge_tts
    if not vc or not vc.is_connected(): raise RuntimeError('Join a voice channel first.')
    exe=ffmpeg_path()
    if not exe: raise RuntimeError('FFmpeg not found. Set FFMPEG_PATH in .env to the full ffmpeg.exe path.')
    async with VOICE_LOCK:
        voice='ar-SA-HamedNeural' if re.search(r'[\u0600-\u06ff]',text) or VOICE_LANG=='ar' else 'en-US-GuyNeural'
        buf=io.BytesIO()
        async for chunk in edge_tts.Communicate(text[:1500],voice).stream():
            if chunk['type']=='audio': buf.write(chunk['data'])
        audio=buf.getvalue()
        if not audio: raise RuntimeError('Edge TTS returned no audio.')
        if not vc.is_connected(): raise RuntimeError('Voice disconnected before playback.')
        state=vc.guild.me.voice
        if state and state.mute: raise RuntimeError('LUKAS is server muted.')
        await vc.guild.change_voice_state(channel=vc.channel,self_mute=False,self_deaf=bool(state and state.self_deaf))
        await asyncio.sleep(0.5)
        proc=await asyncio.create_subprocess_exec(exe,'-hide_banner','-loglevel','error','-i','pipe:0','-f','s16le','-ar','48000','-ac','2','pipe:1',stdin=asyncio.subprocess.PIPE,stdout=asyncio.subprocess.PIPE,stderr=asyncio.subprocess.PIPE)
        pcm,err=await asyncio.wait_for(proc.communicate(audio),60)
        if proc.returncode or len(pcm)<3840:
            raise RuntimeError('FFmpeg decoding failed: '+err.decode(errors='replace')[:300])
        class MemoryPCM(discord.AudioSource):
            def __init__(self,data): self.data=io.BytesIO(data); self.frames=0
            def read(self):
                frame=self.data.read(3840)
                if not frame: return b''
                self.frames+=1
                return frame.ljust(3840,b'\x00')
            def cleanup(self): self.data.close()
        source=MemoryPCM(pcm)
        loop=asyncio.get_running_loop()
        done=loop.create_future()
        def finish(error):
            def resolve():
                if not done.done(): done.set_result(error)
            loop.call_soon_threadsafe(resolve)
        try:
            vc.play(source,after=finish)
            error=await asyncio.wait_for(done,len(pcm)/192000+15)
            if error: raise error
            if source.frames==0: raise RuntimeError('No audio frames played.')
            logging.info('Voice playback: %s frames sent to player',source.frames)
        finally:
            if vc.is_playing(): vc.stop()
            source.cleanup()

async def end_voice_chat(g):
    global VOICE_TASK
    if VOICE_TASK:
        VOICE_TASK.cancel(); VOICE_TASK=None
    vc=g.voice_client
    if vc and hasattr(vc,'is_listening') and vc.is_listening(): vc.stop_listening()
    if vc and vc.is_connected(): await g.change_voice_state(channel=vc.channel,self_mute=False,self_deaf=True)

async def connect_owner(i,receive=False):
    global VOICE_AWAY
    channel=i.user.voice.channel if i.user.voice else None
    if not channel: raise ValueError('Join a voice channel first.')
    await end_voice_chat(i.guild)
    VOICE_AWAY=True
    vc=i.guild.voice_client
    if receive:
        from discord.ext import voice_recv
        if vc and not isinstance(vc,voice_recv.VoiceRecvClient):
            await vc.disconnect(force=True); vc=None
        if not vc: vc=await channel.connect(cls=voice_recv.VoiceRecvClient,self_deaf=False,self_mute=False)
    elif not vc: vc=await channel.connect(self_deaf=True,self_mute=False)
    if vc.channel.id!=channel.id: await vc.move_to(channel)
    await i.guild.change_voice_state(channel=channel,self_deaf=not receive,self_mute=False)
    return vc

@bot.tree.command(description='Join your voice channel')
async def join(i:discord.Interaction):
    await i.response.defer(ephemeral=True); await connect_owner(i); await i.followup.send('Joined your voice channel.',ephemeral=True)

@bot.tree.command(description='Return to BOT.VC and stop listening')
async def leave(i:discord.Interaction):
    global VOICE_AWAY
    await end_voice_chat(i.guild); VOICE_AWAY=False
    vc=i.guild.voice_client
    dest=discord.utils.get(i.guild.voice_channels,name='BOT.VC')
    if vc and dest: await vc.move_to(dest)
    await reply(i,'Voice','Returning to BOT.VC.')

@bot.tree.command(description='Read text aloud in your voice channel')
async def speak(i:discord.Interaction,text:str):
    await i.response.defer(ephemeral=True); vc=await connect_owner(i); await say(vc,text); await i.followup.send('Finished speaking.',ephemeral=True)

@bot.tree.command(description='Ask Gemini and hear its response')
async def voice_ask(i:discord.Interaction,prompt:str):
    await i.response.defer(ephemeral=True); vc=await connect_owner(i); answer=await voice_answer(prompt); await say(vc,answer); await i.followup.send(embed=embed('Voice AI',answer),ephemeral=True)

@bot.tree.command(description='Stop speaking and listening')
async def stop(i:discord.Interaction):
    await end_voice_chat(i.guild)
    if i.guild.voice_client: i.guild.voice_client.stop()
    await reply(i,'Voice','Stopped.')

@bot.tree.command(description='Set voice language to English or Arabic')
@app_commands.choices(language=[app_commands.Choice(name='English',value='en'),app_commands.Choice(name='Arabic',value='ar')])
async def voice_language(i:discord.Interaction,language:app_commands.Choice[str]):
    global VOICE_LANG
    VOICE_LANG=language.value; await reply(i,'Voice',language.name)

def transcribe_pcm(raw):
    global WHISPER
    import numpy as np
    from faster_whisper import WhisperModel
    if WHISPER is None: WHISPER=WhisperModel('base',device='cpu',compute_type='int8')
    samples=np.frombuffer(raw,dtype='<i2').reshape(-1,2).astype(np.float32).mean(axis=1)/32768
    samples=samples[:len(samples)//3*3].reshape(-1,3).mean(axis=1)
    segments,_=WHISPER.transcribe(samples,language=VOICE_LANG,vad_filter=True,beam_size=1)
    return ' '.join(x.text.strip() for x in segments).strip()

@bot.tree.command(description='Enable owner-only microphone AI chat in an empty voice channel')
async def voice_chat(i:discord.Interaction):
    global VOICE_TASK
    await i.response.defer(ephemeral=True)
    if not i.user.voice or any(not m.bot and m.id!=OWNER for m in i.user.voice.channel.members):
        return await i.followup.send('Join a voice channel alone first. Listening stops if another person joins.',ephemeral=True)
    from discord.ext import voice_recv
    vc=await connect_owner(i,True)
    lock=threading.Lock(); data=bytearray(); last=0.; busy=False
    class Sink(voice_recv.AudioSink):
        def wants_opus(self): return False
        def write(self,user,packet):
            nonlocal last
            if not user or user.id!=OWNER or busy or vc.is_playing(): return
            pcm=packet.pcm
            if not pcm: return
            import numpy as np
            loud=np.max(np.abs(np.frombuffer(pcm,dtype='<i2').astype(np.int32)))>350
            with lock:
                if loud: last=time.monotonic()
                if (loud or data) and len(data)<48000*4*15: data.extend(pcm)
        def cleanup(self):
            with lock: data.clear()
    vc.listen(Sink())
    async def session():
        nonlocal busy
        try:
            until=time.monotonic()+600
            while vc.is_connected() and vc.is_listening() and time.monotonic()<until:
                if not any(m.id==OWNER for m in vc.channel.members) or any(not m.bot and m.id!=OWNER for m in vc.channel.members): break
                await asyncio.sleep(.2)
                raw=None
                with lock:
                    if data and (time.monotonic()-last>1.1 or len(data)>=48000*4*15):
                        raw=bytes(data); data.clear(); busy=True
                if raw:
                    try:
                        if len(raw)>=48000*4*.4:
                            text=await asyncio.to_thread(transcribe_pcm,raw)
                            if text: await say(vc,await voice_answer(text))
                    finally: busy=False
        except asyncio.CancelledError: raise
        except Exception: logging.exception('Voice conversation failed')
        finally:
            if vc.is_listening(): vc.stop_listening()
            if vc.is_connected(): await i.guild.change_voice_state(channel=vc.channel,self_deaf=True,self_mute=False)
    VOICE_TASK=asyncio.create_task(session())
    await i.followup.send('Listening to your microphone only, for up to 10 minutes. Speech is transcribed locally; text goes to Gemini and Edge TTS. Use /voice_chat_off to stop.',ephemeral=True)

@bot.tree.command(description='Disable microphone conversations')
async def voice_chat_off(i:discord.Interaction):
    await end_voice_chat(i.guild); await reply(i,'Voice','Microphone listening disabled.')

@bot.tree.command(description='Check voice and audio dependencies')
async def voice_status(i:discord.Interaction):
    vc=i.guild.voice_client
    await reply(i,'Voice',f'Connected: {bool(vc and vc.is_connected())}\nListening: {bool(vc and hasattr(vc,"is_listening") and vc.is_listening())}\nFFmpeg: {bool(ffmpeg_path())}\nLanguage: {VOICE_LANG}')

if __name__=='__main__': bot.run(TOKEN)
