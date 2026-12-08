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
intents=discord.Intents.default(); intents.message_content=True; intents.members=True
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
        channels = list(g.channels)  # Use supported cached channel types; avoid InvalidData for type 20.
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
# A single reply per public #chat every ten minutes; no database or disk writes.
GREETING_COOLDOWN_SECONDS = 10 * 60
GREETING_LAST_REPLY = {}
GREETING_PATTERN = re.compile(r'^(?:hi+|hello+|hey+)(?:[\s!?.]*)(?:(?:everyone|guys|lukas)[\s!?.]*)?$',re.I)

async def reply_to_greeting(m):
    if (m.channel.name!='chat' or not m.channel.permissions_for(m.guild.default_role).view_channel
            or not m.channel.permissions_for(m.guild.me).send_messages
            or m.attachments or not GREETING_PATTERN.fullmatch(m.content.strip())):
        return
    now=asyncio.get_running_loop().time()
    last=GREETING_LAST_REPLY.get(m.channel.id,-GREETING_COOLDOWN_SECONDS)
    if now-last<GREETING_COOLDOWN_SECONDS: return
    greetings=(
        '👋 Hey! Welcome to **MineTube**! 🎬 Hope you enjoy your stay! 💚',
        '❤️ Hello! Great to see you in **MineTube**! Have fun exploring! 🔥',
        '🎮 Hey there! Check out #channel-access to follow your favorite creators! ✨',
    )
    try:
        await m.reply(greetings[m.id%len(greetings)],mention_author=False,
                      allowed_mentions=discord.AllowedMentions.none())
    except discord.HTTPException:
        logging.exception('Could not send greeting in #%s',m.channel.name)
    else:
        GREETING_LAST_REPLY[m.channel.id]=now

@bot.event
async def on_message(m):
    if (m.author.bot or not m.guild or m.guild.id!=GUILD
            or not isinstance(m.channel,discord.TextChannel)):
        return
    # Greetings are available to every member but only in public #chat.
    await reply_to_greeting(m)
    # Preserve the owner-only Discord vault sorter unchanged.
    if m.author.id!=OWNER: return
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
@bot.tree.command(description='Clear recent messages in this channel (owner only)')
@app_commands.describe(
    count='Number of recent messages to delete (1-100; default 50)',
    confirm='Set True to permanently delete the messages'
)
async def clearm(i:discord.Interaction,
                 count:app_commands.Range[int,1,100]=50,
                 confirm:bool=False):
    if not isinstance(i.channel, (discord.TextChannel, discord.Thread)):
        return await reply(i,'Clear messages','Use this command in a text channel or thread.')
    if not confirm:
        return await reply(
            i,'Confirm message deletion',
            f'This will permanently delete up to {count} recent messages in {i.channel.mention}, '
            'including pinned messages. Run /clearm with confirm:True to continue.'
        )
    await i.response.defer(ephemeral=True)
    if not i.channel.permissions_for(i.guild.me).manage_messages:
        return await i.followup.send(
            'I need the Manage Messages permission in this channel.',ephemeral=True
        )
    deleted=await i.channel.purge(limit=count,reason=f'LUKAS /clearm by owner {i.user.id}')
    await i.followup.send(
        f'Deleted {len(deleted)} message(s) in {i.channel.mention}.',ephemeral=True
    )

@bot.tree.command(description='Show settings')
async def settings(i:discord.Interaction): await reply(i,'Settings','Discord-only storage. Gemini AI configured: '+str(bool(os.getenv('GEMINI_API_KEY','').strip() not in ('','YOUR_GEMINI_API_KEY'))))
HELP_GROUPS = {
    'voice': ('🎙️','Voice AI','Speak and converse with LUKAS.',0x57F287,('speak','voice_ask','voice_chat','voice_chat_off','join','leave','stop','voice_language','voice_status')),
    'files': ('📁', 'File & Media', 'Upload, organize and browse your vault.', 0x3498DB, ('upload','bookmark','search_library','files','media','links','storage','clean_library','import_legacy')),
    'youtube': ('🔴', 'YouTube Management', 'Manage creators, subscriptions and regular video imports.', 0xED4245, ('add_youtuber','remove_youtuber','list_youtubers','youtube_request_setup','youtube_setup','youtube_status','youtube_import','youtube_check','refresh_creator_access','set_creator_emoji')),
    'cpvp': ('⚔️', 'Crystal PvP & MCTiers', 'Manage ranked creators for #w-youtube.', 0x9B59B6, ('add_cpvper','remove_cpvper')),
    'admin': ('🛡️', 'Server Administration', 'Manage channels, roles and server security.', 0xF1C40F, ('setup','community_setup','channel_create','create_channel','remove_channel','role_create','lockdown','purge','clearm','cleanup_server')),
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
    e.set_footer(text=f'LUKAS v2.9.13 • Discord-only • {len(cmds)} commands')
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
    logging.error('Command failed: %s',type(error).__name__,exc_info=(type(error),error,error.__traceback__))
    msg='Operation failed: '+str(getattr(error,'original',error))[:300]
    try:
        if i.response.is_done(): await i.followup.send(msg,ephemeral=True)
        else: await i.response.send_message(msg,ephemeral=True)
    except discord.HTTPException as exc:
        # An interaction token expires after about 15 minutes, so a second
        # followup cannot be used to report a previously-expired followup.
        logging.warning('Cannot send command error to expired interaction: HTTP %s',exc.status)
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

def make_video_card(g,creator_name,handle,video_id,title,published=None,archived=False):
    """Use one consistent visual announcement for every MineTube creator."""
    url='https://www.youtube.com/watch?v='+video_id
    channel_url='https://www.youtube.com/@'+handle.lstrip('@')
    safe_title=(title or 'New Minecraft video')[:256]
    safe_handle=discord.utils.escape_markdown(discord.utils.escape_mentions(handle))
    e=discord.Embed(
        title=safe_title,
        url=url,
        description=(
            f'**{safe_handle}** has a new video on YouTube! 🔥'
            if not archived else f'Watch more from **{safe_handle}** on MineTube! 🎬'
        ),
        color=0xFF1F3D,
    )
    avatar=find_creator_emoji(g,creator_name,handle)
    if avatar is not None:
        e.set_author(name=f'🔴 @{handle}  •  M I N E T U B E',
                     url=channel_url,icon_url=str(avatar.url))
    else:
        e.set_author(name=f'🔴 @{handle}  •  M I N E T U B E',url=channel_url)
    e.add_field(name='🎬 YouTube Creator',value=f'[@{safe_handle}]({channel_url})',inline=True)
    access=g.get_channel(CHANNEL_ACCESS_ID)
    if isinstance(access,discord.TextChannel):
        e.add_field(name='🔔 Notifications',value=f'[Manage access]({access.jump_url})',inline=True)
    e.set_image(url='https://i.ytimg.com/vi/'+video_id+'/hqdefault.jpg')
    if published:
        try: e.timestamp=discord.utils.parse_time(published)
        except (ValueError,TypeError): pass
    e.set_footer(text='MineTube • Minecraft creators • YouTube uploads')
    view=discord.ui.View(timeout=None)
    view.add_item(discord.ui.Button(label='Watch Video',emoji='▶️',url=url))
    view.add_item(discord.ui.Button(label='Creator Channel',emoji='📺',url=channel_url))
    if isinstance(access,discord.TextChannel):
        view.add_item(discord.ui.Button(label='Manage Alerts',emoji='🔔',url=access.jump_url))
    return e,view

async def send_creator_video(g,ch,name,handle,video_id,title,published=None,
                             ping=True,archived=False):
    e,view=make_video_card(g,name,handle,video_id,title,published,archived=archived)
    content=None
    allowed=discord.AllowedMentions.none()
    if ping:
        role=await access_role(g,name)
        if not (role.mentionable or ch.permissions_for(g.me).mention_everyone):
            raise ValueError('LUKAS needs Mention Everyone permission to ping '+name+' subscribers')
        icon=find_creator_emoji(g,name,handle)
        accent=f' {icon}' if icon else ' 🔴'
        content=f'{role.mention}{accent} **New video from @{handle}!**'
        allowed=discord.AllowedMentions(roles=[role],everyone=False,users=False,replied_user=False)
    return await ch.send(content=content,embed=e,view=view,allowed_mentions=allowed)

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
                    feed_rows=root.findall('a:entry',ns)
                    entries=[(e.findtext('yt:videoId',namespaces=ns),e.findtext('a:title',namespaces=ns)) for e in feed_rows]
                    entries=[(v,t) for v,t in entries if v and re.fullmatch(r'[\w-]{11}',v)]
                    published_by_id={e.findtext('yt:videoId',namespaces=ns):e.findtext('a:published',namespaces=ns)
                                     for e in feed_rows}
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
                            await send_creator_video(g,ch,name,handle,v,t,
                                                     published_by_id.get(v),ping=True)
                        await ch.edit(topic=topic(v))
                except Exception as exc:
                    logging.exception('YouTube tracker @%s failed; checkpoint was kept so it can retry',handle)

@tasks.loop(minutes=5)
async def youtube_poll():
    g=bot.get_guild(GUILD)
    if not g:
        logging.warning('YouTube poll skipped: configured guild is not cached')
        return
    # Do not let one broken integration permanently stop the polling loop.
    try:
        await tracker_check(g)
    except Exception:
        logging.exception('YouTube poll failed; retrying on next cycle')
    try:
        await pvp_check(g)
    except Exception:
        logging.exception('PvP poll failed; regular YouTube polling remains active')

@bot.tree.command(description='Create YouTube tracker channels and initialize upload monitoring')
async def youtube_setup(i:discord.Interaction):
    await i.response.defer(ephemeral=True)
    channels=await tracker_channels(i.guild)
    await tracker_check(i.guild)
    await i.followup.send('\n'.join(f'{ch.mention}: '+('initialized' if 'LUKAS-YT:' in (ch.topic or '') else 'not initialized; check terminal') for ch in channels.values()),ephemeral=True)

@bot.tree.command(description='Recover one missed regular YouTube upload and ping the channel subscribers')
@app_commands.describe(creator='Tracked name such as wemmbu or @wemmbumc',video_url='Full YouTube watch URL (not a Shorts URL)')
async def youtube_recover(i:discord.Interaction,creator:str,video_url:str):
    await i.response.defer(ephemeral=True)
    key=creator.strip().lstrip('@').casefold()
    name=next((n for n,h in TRACKERS.items() if key in (n.casefold(),h.casefold())),None)
    if name is None:
        return await i.followup.send('This creator is not in the tracker registry.',ephemeral=True)
    parsed=urlparse(video_url.strip())
    if (parsed.scheme!='https' or (parsed.hostname or '').lower() not in
        ('youtube.com','www.youtube.com','m.youtube.com') or parsed.path!='/watch'):
        return await i.followup.send('Use a full regular-video link: https://www.youtube.com/watch?v=VIDEO_ID. Shorts links are not accepted.',ephemeral=True)
    vid=youtube_id(video_url)
    if not vid:
        return await i.followup.send('Invalid YouTube video ID.',ephemeral=True)
    cat=youtube_category(i.guild)
    ch=discord.utils.get(cat.text_channels,name=name) if cat else None
    if ch is None:
        return await i.followup.send('Creator Discord channel missing; run /youtube_status.',ephemeral=True)
    url='https://www.youtube.com/watch?v='+vid
    async with TRACK_LOCK:
        async for msg in ch.history(limit=None):
            if msg.author.id!=i.guild.me.id: continue
            if any(youtube_id(e.url or '')==vid for e in msg.embeds) or any(youtube_id(u)==vid for u in re.findall(r'https?://[^\s<>]+',msg.content)):
                return await i.followup.send('This video has already been posted: '+msg.jump_url,ephemeral=True)
        role=await access_role(i.guild,name)
        if not (role.mentionable or ch.permissions_for(i.guild.me).mention_everyone):
            return await i.followup.send('LUKAS lacks permission to mention the creator access role.',ephemeral=True)
        title=f'New video by @{TRACKERS[name]}'
        try:
            async with aiohttp.ClientSession(timeout=aiohttp.ClientTimeout(total=8)) as session:
                async with session.get('https://www.youtube.com/oembed',
                                       params={'url':url,'format':'json'}) as r:
                    if r.status==200: title=(await r.json()).get('title') or title
        except (aiohttp.ClientError,asyncio.TimeoutError,ValueError):
            pass
        msg=await send_creator_video(i.guild,ch,name,TRACKERS[name],vid,title,ping=True)
    await i.followup.send('Recovered video and mentioned subscribers: '+msg.jump_url,ephemeral=True)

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

# Preferred names match custom emojis visible in the MineTube emoji list.
CREATOR_EMOJI_ALIASES={
    'wemmbu': ('wemmbu_head','wemmbu'),
    'parrotx2': ('ParrotX2_head','parrotx2'),
    'k1rbe': ('K1RBE_head','k1rbe'),
    'allyly': ('Allyly_head','real-allyly','allyly'),
    'flamefrags': ('FlameFrag_head','FlameFrags_head','flamefrags'),
    'spokeishere': ('SpokeIsHere_head','spokeishere'),
    'drdonutt': ('DrDonutt_head','drdonutt'),
    'mrbeast': ('mrbeast',),
}

def emoji_name_key(name):
    return re.sub(r'[^a-z0-9]','',str(name).casefold())

def emoji_id(value):
    if getattr(value,'id',None): return int(value.id)
    match=re.fullmatch(r'<a?:[A-Za-z0-9_]+:(\d+)>',str(value))
    return int(match.group(1)) if match else None

def emoji_identity(value):
    number=emoji_id(value)
    return ('custom',number) if number else ('unicode',str(value))

def find_creator_emoji(g,name,handle=None):
    names=CREATOR_EMOJI_ALIASES.get(name.casefold(),())
    wanted=[*names,name+'_head',name,*([] if not handle else (handle+'_head',handle))]
    pool={emoji_name_key(e.name):e for e in g.emojis if e.available}
    for label in wanted:
        match=pool.get(emoji_name_key(label))
        if match is not None: return match
    return None

def emoji_for_reaction(g,configured):
    number=emoji_id(configured)
    if number:
        return g.get_emoji(number)
    return configured

async def sync_creator_emojis(g):
    """Auto-choose uploaded custom heads without overwriting manual custom picks."""
    before=EMOJIS.copy()
    used={emoji_identity(e) for e in EMOJIS.values()}
    for name,handle in TRACKERS.items():
        current=EMOJIS.get(name)
        number=emoji_id(current) if current else None
        if number and g.get_emoji(number) is not None: continue
        candidate=find_creator_emoji(g,name,handle)
        if candidate is not None:
            proposed=emoji_identity(candidate)
            if proposed not in used or proposed==emoji_identity(current):
                if current: used.discard(emoji_identity(current))
                EMOJIS[name]=str(candidate)
                used.add(proposed)
                continue
        if number and g.get_emoji(number) is None:
            # The custom emoji was removed: find a safe Unicode fallback.
            fallback=next((e for e in EXTRA_EMOJIS if emoji_identity(e) not in used),'🎮')
            used.discard(emoji_identity(current))
            EMOJIS[name]=fallback
            used.add(emoji_identity(fallback))
    if EMOJIS!=before:
        try:
            await save_config(g)
        except Exception:
            EMOJIS.clear(); EMOJIS.update(before)
            raise
        logging.info('MineTube custom creator emojis synchronized (%s updated)',
                     sum(before.get(n)!=e for n,e in EMOJIS.items()))

def access_panel_embed():
    lines=[f'{emoji}  **{name}**' for name,emoji in EMOJIS.items() if name in TRACKERS]
    e=discord.Embed(
        title='🎮 MineTube | Creator Access',
        description=(
            '**Choose the YouTubers you want to follow!**\n\n'
            'React with a creator emoji to unlock their channel and receive upload alerts.\n'
            'Remove your reaction to leave the channel.\n\n'
            + ('\n'.join(lines) if lines else '_No creators tracked yet._')
            + '\n\n💚 Your feed, your favorite creators.'
        ),color=0xED4245)
    e.set_footer(text=PANEL)
    return e

async def update_panel_reactions(g,panel):
    wanted={emoji_identity(value):value for name,value in EMOJIS.items() if name in TRACKERS}
    existing={emoji_identity(reaction.emoji) for reaction in panel.reactions}
    # Add new icons *before* removing old ones so a permission error does not
    # leave the panel without working reaction buttons.
    additions_ok=True
    for ident,value in wanted.items():
        if ident in existing: continue
        usable=emoji_for_reaction(g,value)
        if usable is None:
            logging.warning('Missing custom emoji for MineTube access: %s',value)
            additions_ok=False
            continue
        try:
            await panel.add_reaction(usable)
        except discord.HTTPException:
            logging.exception('Could not add MineTube access reaction %s',value)
            additions_ok=False
    if additions_ok:
        for reaction in panel.reactions:
            if emoji_identity(reaction.emoji) not in wanted:
                try: await panel.clear_reaction(reaction.emoji)
                except discord.HTTPException:
                    logging.exception('Could not clear obsolete access reaction')
async def owner_member(g):
    return g.get_member(OWNER) or await g.fetch_member(OWNER)
async def private_overwrites(g):
    return {g.default_role:discord.PermissionOverwrite(view_channel=False),g.me:discord.PermissionOverwrite(view_channel=True,send_messages=True,read_message_history=True),await owner_member(g):discord.PermissionOverwrite(view_channel=True,send_messages=True,read_message_history=True)}
async def community_channel(g,cat,name,perms):
    ch=discord.utils.get(cat.text_channels,name=name)
    if ch: await ch.edit(overwrites=perms)
    else: ch=await g.create_text_channel(name,category=cat,overwrites=perms)
    return ch
def existing_access_role(g,name):
    # Search both names so old roles (and their existing members) survive upgrades.
    legacy=discord.utils.get(g.roles,name='LUKAS Access: '+name)
    if legacy is not None: return legacy
    return (discord.utils.get(g.roles,name=name)
            or discord.utils.get(g.roles,name='YT • '+name))

async def access_role(g,name):
    role=existing_access_role(g,name)
    if role is None:
        role=await g.create_role(name=name,permissions=discord.Permissions.none(),
                                 reason='MineTube creator subscription')
    if role.managed or role.permissions.value or role>=g.me.top_role:
        raise ValueError('Unsafe or unmanageable access role: '+name)
    # Renaming keeps the role ID and all members; never delete/recreate roles.
    if role.name.startswith('LUKAS Access: '):
        target_name=name
        collision=discord.utils.get(g.roles,name=target_name)
        if collision is not None and collision.id!=role.id:
            target_name='YT • '+name
            collision=discord.utils.get(g.roles,name=target_name)
        if collision is None or collision.id==role.id:
            try:
                await role.edit(name=target_name,reason='Shorten MineTube creator role name')
            except discord.HTTPException:
                # A missing Manage Roles permission must never stop video alerts.
                logging.warning('Could not shorten creator role %s; continuing with existing role',name)
        else:
            logging.warning('Role rename skipped: short names already in use for %s',name)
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
        await sync_creator_emojis(g)
        e=access_panel_embed()
        if panel: await panel.edit(embed=e)
        else: panel=await access.send(embed=e,allowed_mentions=MENTIONS)
        await update_panel_reactions(g,panel)
        await access.edit(topic=f'{PANEL}:{panel.id}')
        existing=None
        async for m in support.history(limit=100):
            if m.author.id==g.me.id and any(e.footer.text=='LUKAS-SUPPORT-V1' for e in m.embeds): existing=m; break
        e=embed('Support Center','Open a private ticket to contact the server owner.'); e.set_footer(text='LUKAS-SUPPORT-V1')
        if existing: await existing.edit(embed=e,view=TicketOpen())
        else: await support.send(embed=e,view=TicketOpen(),allowed_mentions=MENTIONS)
    await ensure_member_channels(g)
    await i.followup.send('Community configured. Review all other channels and administrator roles before inviting members.',ephemeral=True)

async def reaction_access(payload,add):
    if payload.guild_id!=GUILD or payload.user_id==bot.user.id: return
    g=bot.get_guild(GUILD); ch=g.get_channel(payload.channel_id) if g else None
    if not isinstance(ch,discord.TextChannel) or ch.name!='channel-access' or not ch.category or ch.category.name!='COMMUNITY' or ch.topic!=f'{PANEL}:{payload.message_id}': return
    identity=emoji_identity(payload.emoji)
    name=next((n for n,e in EMOJIS.items()
               if n in TRACKERS and emoji_identity(e)==identity),None)
    if not name: return
    try:
        member=getattr(payload,'member',None) or await g.fetch_member(payload.user_id)
        if member.bot: return
        role=existing_access_role(g,name)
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
@bot.tree.command(description='Remove a text channel and announce YouTuber removals with a reason')
@app_commands.describe(
    channel='The channel to remove',
    reason='Why this channel is being removed (shown to viewers for YouTube channels)',
    confirm='Set True to permanently delete the channel and its messages'
)
async def remove_channel(i:discord.Interaction,channel:discord.TextChannel,reason:str,confirm:bool=False):
    reason = ' '.join(reason.split()).strip()
    if not reason:
        return await reply(i,'Reason required','Give a reason for removing this channel.')
    if len(reason)>300:
        return await reply(i,'Reason too long','Keep the reason under 300 characters.')
    yt_cat = youtube_category(i.guild)
    is_youtuber = bool(yt_cat and channel.category_id==yt_cat.id and
                       channel.name not in ('w-youtube',CONFIG_NAME))
    # Deleting a tracked YouTuber's channel without unregistering it would
    # cause the next tracker setup to recreate it.
    tracked = is_youtuber and channel.name in TRACKERS
    creator = TRACKERS.get(channel.name, channel.name) if is_youtuber else None
    if not confirm:
        detail = (f'This permanently deletes {channel.mention} and its messages.\n'
                  + ('The creator will also be removed from YouTube tracking, '
                     'and viewers will receive an announcement.\n' if tracked else
                     'Viewers will receive an announcement.\n' if is_youtuber else '')
                  + f'Reason: {discord.utils.escape_mentions(reason)}\n'
                  'Set confirm to True to proceed.')
        return await reply(i,'Confirm channel removal',detail)
    await i.response.defer(ephemeral=True)
    async with TRACK_LOCK:
        original_handle = TRACKERS.get(channel.name) if tracked else None
        original_emoji = EMOJIS.get(channel.name) if tracked else None
        if tracked:
            TRACKERS.pop(channel.name)
            EMOJIS.pop(channel.name,None)
            try:
                await save_config(i.guild)
            except Exception:
                TRACKERS[channel.name]=original_handle
                if original_emoji is not None: EMOJIS[channel.name]=original_emoji
                raise
        try:
            await channel.delete(reason=f'Owner confirmed removal: {reason}'[:512])
        except Exception:
            if tracked:
                TRACKERS[channel.name]=original_handle
                if original_emoji is not None: EMOJIS[channel.name]=original_emoji
                try: await save_config(i.guild)
                except Exception: logging.exception('Failed restoring tracker after deletion error')
            raise
        if tracked:
            role = existing_access_role(i.guild,channel.name)
            if role and not role.managed and not role.permissions.value and role<i.guild.me.top_role:
                try: await role.delete(reason='Tracked YouTuber channel removed')
                except discord.HTTPException: logging.exception('Could not remove creator access role')
            try: await refresh_access(i.guild)
            except discord.HTTPException: logging.exception('Could not update access panel')
    note = ''
    if is_youtuber:
        try:
            result = await announce_youtuber_removal(i.guild,creator,reason,i.channel)
            note = ('\nAnnouncement: '+result if result.startswith('https://')
                    else '\nAnnouncement not posted: '+result)
        except discord.HTTPException:
            logging.exception('Failed to announce removed YouTuber channel')
            note = '\nAnnouncement failed; check bot permissions.'
    await i.followup.send(f'Removed #{channel.name}.'+note,ephemeral=True)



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
            channels=list(g.channels)  # Avoid InvalidData for unsupported channel types.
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
        await send_creator_video(g,ch,name,handle,v,title,ping=False,archived=True)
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

# Welcome and YouTube application system. State is kept in Discord messages.
REQUEST_PANEL_MARKER='LUKAS-YOUTUBE-REQUEST-PANEL-V1'
REQUEST_MARKER='LUKAS-YT-APPLICATION'
REQUEST_LOCK=asyncio.Lock()
MEMBER_CHANNEL_LOCK=asyncio.Lock()

def request_channel(g):
    """Public application form channel."""
    return discord.utils.get(g.text_channels,name='youtube-request')

def review_channel(g):
    """Private owner-only application inbox."""
    return discord.utils.get(g.text_channels,name='youtube-review')

def decisions_channel(g):
    """Public application decisions (no private application answers)."""
    return discord.utils.get(g.text_channels,name='requests')

async def migrate_visible_applications(g, public_form, private_inbox):
    """Move existing LUKAS applications out of public view without losing submissions."""
    migrated = 0
    async for old in public_form.history(limit=None):
        if old.author.id != g.me.id or not old.embeds:
            continue
        e = old.embeds[0]
        marker = e.footer.text or ''
        if not marker.startswith(REQUEST_MARKER + ':'):
            continue
        # Duplicate detection makes the move restart-safe if a delete fails.
        copied = False
        async for private_msg in private_inbox.history(limit=None):
            if private_msg.author.id != g.me.id or not private_msg.embeds:
                continue
            pe = private_msg.embeds[0]
            if (pe.footer.text == marker and pe.to_dict() == e.to_dict()):
                copied = True
                break
        if not copied:
            pending = marker.startswith(REQUEST_MARKER + ':PENDING:')
            await private_inbox.send(embed=e, view=YTReviewView() if pending else None,
                                     allowed_mentions=MENTIONS)
        await old.delete(reason='Move private YouTube application out of public view')
        migrated += 1
    if migrated:
        logging.info('Moved %s YouTube applications to private owner inbox',migrated)

async def ensure_member_channels(g):
    """Create/reuse public form, private inbox, and public decision feed."""
    async with MEMBER_CHANNEL_LOCK:
        owner=await owner_member(g)
        public_overwrites={
            g.default_role:discord.PermissionOverwrite(view_channel=True,read_message_history=True,send_messages=False),
            g.me:discord.PermissionOverwrite(view_channel=True,send_messages=True,read_message_history=True,embed_links=True),
            owner:discord.PermissionOverwrite(view_channel=True,send_messages=True,read_message_history=True),
        }
        private_overwrites={
            g.default_role:discord.PermissionOverwrite(view_channel=False),
            g.me:discord.PermissionOverwrite(view_channel=True,send_messages=True,read_message_history=True,embed_links=True),
            owner:discord.PermissionOverwrite(view_channel=True,send_messages=True,read_message_history=True),
        }
        cat=discord.utils.get(g.categories,name='COMMUNITY')
        if cat is None:
            cat=await g.create_category('COMMUNITY',reason='LUKAS welcome and requests')
        welcome=discord.utils.get(g.text_channels,name='welcome')
        if welcome is None:
            welcome=await g.create_text_channel('welcome',category=cat,overwrites=public_overwrites,
                                                topic='👋 Welcome to our community!',reason='LUKAS welcome system')
        public_form=request_channel(g)
        if public_form is None:
            public_form=await g.create_text_channel('youtube-request',category=cat,overwrites=public_overwrites,
                                         topic='🎬 Submit a private YouTube creator application')
        else:
            await public_form.edit(overwrites=public_overwrites,reason='Keep YouTube applications private')
        inbox=review_channel(g)
        if inbox is None:
            inbox=await g.create_text_channel('youtube-review',category=cat,overwrites=private_overwrites,
                                             topic='🔒 Private applications – owner review only')
        else:
            await inbox.edit(overwrites=private_overwrites,reason='Owner-only YouTube application inbox')
        decisions=decisions_channel(g)
        if decisions is None:
            decisions=await g.create_text_channel('requests',category=cat,overwrites=public_overwrites,
                                                  topic='✅❌ YouTube request decisions')
        else:
            await decisions.edit(overwrites=public_overwrites,reason='Public YouTube request results')
        await migrate_visible_applications(g,public_form,inbox)
        panel=None
        async for msg in public_form.history(limit=100):
            if msg.author.id==g.me.id and any(e.footer.text==REQUEST_PANEL_MARKER for e in msg.embeds):
                panel=msg; break
        card=discord.Embed(title='🎬 Suggest a YouTuber!',color=0x5865F2,
            description=('Want a creator added to our server? ✨\n\n'
                         'Click **Apply Now** and answer three questions:\n'
                         '1. **YouTuber name / @handle**\n'
                         '2. **What kind of content do they make?**\n'
                         '3. **Why should we add them?**\n\n'
                         '🔒 Your answers are reviewed **privately by the owner**.\n'
                         '📣 Approved and denied results are posted in **#requests**. 💚'))
        card.set_footer(text=REQUEST_PANEL_MARKER)
        if panel is None:
            await public_form.send(embed=card,view=YTRequestPanel(),allowed_mentions=MENTIONS)
        else:
            await panel.edit(embed=card,view=YTRequestPanel())
        return welcome,public_form,inbox,decisions

async def publish_request_decision(g,requester_id,handle,approved):
    """Post only creator, requester and outcome to #requests, never full application answers."""
    dest=decisions_channel(g)
    if dest is None:
        return None
    creator=discord.utils.escape_mentions(discord.utils.escape_markdown(str(handle)))
    status='✅ APPROVED' if approved else '❌ DENIED'
    title='🎉 YOUTUBER REQUEST APPROVED!' if approved else '📢 YOUTUBER REQUEST UPDATE'
    description=(f'Hey <@{requester_id}>! 👋\n\n'
                 f'Your request for **{creator}** has been **{"approved" if approved else "denied"}**. '
                 + ('🔥\n\nThe creator has been added to the server! Check **#channel-access** to unlock their channel. 💚'
                    if approved else '💚\n\nThanks for your suggestion! Feel free to request another creator. ✨'))
    e=discord.Embed(title=title,description=description,color=0x57F287 if approved else 0xED4245)
    e.set_footer(text='LUKAS YouTube Requests')
    return await dest.send(content=f'<@{requester_id}>',embed=e,
        allowed_mentions=discord.AllowedMentions(users=[discord.Object(id=requester_id)],roles=False,everyone=False))

@bot.event
async def on_member_join(member):
    if member.guild.id!=GUILD or member.bot: return
    ch=discord.utils.get(member.guild.text_channels,name='welcome')
    if ch is None: return
    e=discord.Embed(title='🎉 Welcome to the server!',color=0x57F287,
        description=(f'Hey {member.mention}! 👋\n\n'
                     'We’re glad you’re here! 💚\n\n'
                     '🎬 Want more YouTube creators? Visit **#youtube-request** to send an application.\n'
                     f'🔓 Choose the channels you want to follow in <#{CHANNEL_ACCESS_ID}>.\n\n'
                     '**Have fun and enjoy your stay!** ✨'))
    e.set_thumbnail(url=member.display_avatar.url)
    e.set_footer(text=f'Member #{member.guild.member_count or "?"}')
    try:
        await ch.send(content=member.mention,embed=e,
            allowed_mentions=discord.AllowedMentions(users=[member],roles=False,everyone=False))
    except discord.HTTPException: logging.exception('Failed sending welcome message')

class YTApplicationModal(discord.ui.Modal,title='🎬 YouTube Channel Application'):
    handle=discord.ui.TextInput(label='YouTuber name / @handle',placeholder='SpokeIsHere',max_length=30,required=True)
    content=discord.ui.TextInput(label='Describe their content',style=discord.TextStyle.paragraph,
        placeholder='What videos do they make?',min_length=10,max_length=900,required=True)
    why=discord.ui.TextInput(label='Why should we add them?',style=discord.TextStyle.paragraph,
        placeholder='Tell us why viewers would enjoy this creator.',min_length=10,max_length=900,required=True)

    async def on_submit(self,i:discord.Interaction):
        if i.guild_id!=GUILD:
            return await i.response.send_message('This application is not available here.',ephemeral=True)
        try: handle=normalize_handle(str(self.handle))
        except ValueError as exc:
            return await i.response.send_message(str(exc),ephemeral=True)
        if any(x.casefold()==handle.casefold() for x in TRACKERS.values()):
            return await i.response.send_message('That creator is already tracked.',ephemeral=True)
        ch=review_channel(i.guild)
        if ch is None:
            return await i.response.send_message('Private review channel unavailable. Ask the owner to run /youtube_request_setup.',ephemeral=True)
        # Application embeds use escaped text; never interpret user-supplied mentions.
        safe=lambda x:discord.utils.escape_mentions(str(x))
        e=discord.Embed(title='📋 New YouTube Application',color=0xFEE75C,
            description=f'**Requested by:** {i.user.mention}\n**Status:** ⏳ Pending review')
        e.add_field(name='🎬 YouTuber',value=safe(handle),inline=False)
        e.add_field(name='📺 Content description',value=safe(self.content),inline=False)
        e.add_field(name='💚 Why add them?',value=safe(self.why),inline=False)
        e.set_footer(text=f'{REQUEST_MARKER}:PENDING:{i.user.id}')
        try:
            async with REQUEST_LOCK:
                # No second pending application from this member for the same creator.
                async for existing in ch.history(limit=200):
                    if (existing.author.id==i.guild.me.id and existing.embeds
                            and existing.embeds[0].footer.text==f'{REQUEST_MARKER}:PENDING:{i.user.id}'
                            and any(f.name=='🎬 YouTuber' and f.value.casefold()==handle.casefold()
                                    for f in existing.embeds[0].fields)):
                        return await i.response.send_message('You already submitted this request. It is pending review.',ephemeral=True)
                post=await ch.send(embed=e,view=YTReviewView(),allowed_mentions=MENTIONS)
        except discord.HTTPException:
            logging.exception('Application submission failed')
            return await i.response.send_message('Failed to submit the application. Please try again.',ephemeral=True)
        await i.response.send_message('✅ Application submitted privately! The owner will review it. Watch #requests for the decision. 💚',ephemeral=True)

class YTRequestPanel(discord.ui.View):
    def __init__(self): super().__init__(timeout=None)
    @discord.ui.button(label='Apply Now',emoji='📝',style=discord.ButtonStyle.primary,
                       custom_id='lukas:yt-request:apply:v1')
    async def apply(self,i:discord.Interaction,button):
        if i.guild_id!=GUILD: return await i.response.send_message('Unavailable.',ephemeral=True)
        await i.response.send_modal(YTApplicationModal())

class YTReviewView(discord.ui.View):
    def __init__(self): super().__init__(timeout=None)

    async def review(self,i,approve):
        if i.guild_id!=GUILD or i.user.id!=OWNER:
            return await i.response.send_message('Only the server owner can review applications.',ephemeral=True)
        if not review_channel(i.guild) or i.channel_id != review_channel(i.guild).id:
            return await i.response.send_message('This review panel is only available in the private review channel.',ephemeral=True)
        await i.response.defer(ephemeral=True)
        async with REQUEST_LOCK:
            msg=i.message
            if not msg or not msg.embeds or not msg.embeds[0].footer.text.startswith(f'{REQUEST_MARKER}:PENDING:'):
                return await i.followup.send('This application has already been reviewed.',ephemeral=True)
            e=msg.embeds[0].copy()
            requester_id=int(msg.embeds[0].footer.text.rsplit(':',1)[-1])
            handle=next((field.value for field in e.fields if field.name=='🎬 YouTuber'),None)
            if not handle: return await i.followup.send('Invalid application data.',ephemeral=True)
            if approve:
                try:
                    name,announcement=await register_youtuber(i.guild,handle,i.channel)
                except Exception as exc:
                    logging.exception('YouTube application approval failed')
                    return await i.followup.send(f'Could not approve @{handle}: {str(exc)[:300]}',ephemeral=True)
                e.color=0x57F287
                e.description=e.description.replace('⏳ Pending review','✅ Approved')
                e.add_field(name='Decision',value=f'✅ Approved by {i.user.mention}',inline=False)
                e.set_footer(text=f'{REQUEST_MARKER}:APPROVED')
                await msg.edit(embed=e,view=None,allowed_mentions=MENTIONS)
                try:
                    await publish_request_decision(i.guild,requester_id,handle,True)
                except discord.HTTPException:
                    logging.exception('Failed to publish approved request to #requests')
                await i.followup.send(f'✅ Approved @{handle}. New creator channel created.\nAnnouncement: {announcement}',ephemeral=True)
                # Archive history without holding up the interactive decision.
                asyncio.create_task(import_creator_history(i.guild,name))
            else:
                e.color=0xED4245
                e.description=e.description.replace('⏳ Pending review','❌ Denied')
                e.add_field(name='Decision',value=f'❌ Denied by {i.user.mention}',inline=False)
                e.set_footer(text=f'{REQUEST_MARKER}:DENIED')
                await msg.edit(embed=e,view=None,allowed_mentions=MENTIONS)
                try:
                    await publish_request_decision(i.guild,requester_id,handle,False)
                except discord.HTTPException:
                    logging.exception('Failed to publish denied request to #requests')
                await i.followup.send('❌ Application denied. No channel was created.',ephemeral=True)

    @discord.ui.button(label='Approve',emoji='✅',style=discord.ButtonStyle.success,
                       custom_id='lukas:yt-request:approve:v1')
    async def approve(self,i:discord.Interaction,button): await self.review(i,True)

    @discord.ui.button(label='Deny',emoji='❌',style=discord.ButtonStyle.danger,
                       custom_id='lukas:yt-request:deny:v1')
    async def deny(self,i:discord.Interaction,button): await self.review(i,False)

@bot.tree.command(description='Create or refresh the welcome and YouTube application channels')
async def youtube_request_setup(i:discord.Interaction):
    await i.response.defer(ephemeral=True)
    welcome,requests,inbox,decisions=await ensure_member_channels(i.guild)
    await i.followup.send(f'✅ Welcome: {welcome.mention}\n🎬 Public application form: {requests.mention}\n🔒 Private owner review: {inbox.mention}\n📣 Public results: {decisions.mention}\n'
                          'Turn on Server Members Intent in the Discord Developer Portal for welcome messages.',ephemeral=True)

STARTUP_LOCK = asyncio.Lock()
@bot.event
async def on_ready():
    async with STARTUP_LOCK:
        if not getattr(bot, 'community_views_registered', False):
            bot.add_view(TicketOpen()); bot.add_view(TicketClose())
            bot.add_view(YTRequestPanel()); bot.add_view(YTReviewView())
            bot.community_views_registered=True

        if not getattr(bot, 'startup_complete', False):
            guild=bot.get_guild(GUILD)
            if guild is None:
                logging.warning('Configured guild unavailable; startup deferred')
                return
            g=discord.Object(id=GUILD)
            try:
                bot.tree.copy_global_to(guild=g)
                await bot.tree.sync(guild=g)
            except discord.HTTPException:
                logging.exception('Command sync failed; existing commands may still work')

            # A new Discord channel type should never shut down the video tracker.
            # Reading from the cached guild avoids fetch_channels() InvalidData.
            try:
                cat=root_category(guild,guild.channels)
                if cat is not None:
                    ROOT_IDS[guild.id]=cat.id
                    logging.info('Using existing vault: %s (%s)',cat.name,cat.id)
                else:
                    logging.warning('Vault not found; use /setup manually if needed')
            except ValueError:
                logging.exception('Vault selection failed; continuing startup')

            try:
                await load_config(guild)
            except Exception:
                logging.exception('Could not load the Discord-stored YouTube registry; refusing to poll with stale defaults')
                bot.youtube_config_loaded=False
            else:
                bot.youtube_config_loaded=True
                try: await sync_creator_emojis(guild)
                except Exception: logging.exception('Custom creator emoji sync failed; using saved emojis')
                try: await secure_trackers(guild)
                except Exception: logging.exception('Tracker permissions/setup failed; existing channels will still be polled')
                try: await refresh_access(guild)
                except Exception: logging.exception('Access panel refresh failed')
            try: await ensure_member_channels(guild)
            except Exception: logging.exception('Welcome/application panel setup failed; YouTube monitoring continues')
            bot.startup_complete=True

        logging.info('LUKAS v2.9.13 Discord-only online as %s',bot.user)
        if getattr(bot,'youtube_config_loaded',False):
            if not youtube_poll.is_running():
                youtube_poll.start()
                logging.info('YouTube watcher STARTED: %d creators; interval 5 minutes',len(TRACKERS))
        else:
            logging.error('YouTube watcher NOT STARTED: Discord registry could not be loaded')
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
            await m.edit(embed=access_panel_embed())
            await update_panel_reactions(g,m)
            return

@bot.tree.command(description='Refresh creator emojis and shorten existing creator role names')
async def refresh_creator_access(i:discord.Interaction):
    await i.response.defer(ephemeral=True)
    async with TRACK_LOCK:
        await sync_creator_emojis(i.guild)
        await secure_trackers(i.guild)
        await refresh_access(i.guild)
    await i.followup.send('✅ Creator access updated! Existing members kept their roles. '
                          'New custom emojis are on #channel-access.',ephemeral=True)

@bot.tree.command(description='Choose one uploaded server emoji for a YouTube creator')
@app_commands.describe(creator='Tracked creator name, e.g. flamefrags',
                       emoji_name='Server emoji name, e.g. FlameFrag_head')
async def set_creator_emoji(i:discord.Interaction,creator:str,emoji_name:str):
    await i.response.defer(ephemeral=True)
    key=creator.strip().lstrip('@').casefold()
    name=next((n for n,h in TRACKERS.items() if key in (n.casefold(),h.casefold())),None)
    if name is None:
        return await i.followup.send('Creator not found in YouTube tracker.',ephemeral=True)
    selected=next((e for e in i.guild.emojis if e.available and
                   emoji_name_key(e.name)==emoji_name_key(emoji_name)),None)
    if selected is None:
        return await i.followup.send('That emoji does not exist or is unavailable in this server.',ephemeral=True)
    if any(other!=name and emoji_identity(v)==emoji_identity(selected)
           for other,v in EMOJIS.items() if other in TRACKERS):
        return await i.followup.send('That emoji is already assigned to another creator.',ephemeral=True)
    async with TRACK_LOCK:
        old=EMOJIS.get(name)
        EMOJIS[name]=str(selected)
        try: await save_config(i.guild)
        except Exception:
            if old is None: EMOJIS.pop(name,None)
            else: EMOJIS[name]=old
            raise
        await refresh_access(i.guild)
    await i.followup.send(f'✅ {selected} set for **{name}**. The panel has been refreshed.',ephemeral=True)

def normalize_handle(handle):
    handle=handle.strip().lstrip('@')
    if not re.fullmatch(r'[A-Za-z0-9_.-]{3,30}',handle): raise ValueError('Enter a valid YouTube handle')
    return handle
# Announce a newly-added YouTube channel to the Viewer role.
# Optionally set ANNOUNCEMENT_CHANNEL_ID in .env to choose the destination.
VIEWER_ROLE_ID = 1578102159218581574
CHANNEL_ACCESS_ID = 1577634748237615295

async def announce_youtuber(g, handle, command_channel=None):
    role = g.get_role(VIEWER_ROLE_ID)
    if role is None:
        logging.warning('New channel announcement skipped: Viewer role %s not found', VIEWER_ROLE_ID)
        return 'Viewer role not found'

    configured = os.getenv('ANNOUNCEMENT_CHANNEL_ID', '').strip()
    if configured:
        if not configured.isdecimal():
            return 'ANNOUNCEMENT_CHANNEL_ID is not a valid channel ID'
        destination = g.get_channel(int(configured))
        candidates = [destination] if destination else []
    else:
        # Prefer a viewer-visible announcement/chat channel. Never announce
        # inside a private vault or the channel-access reaction panel.
        preferred = ('announcements', 'announcement', 'updates', 'chat')
        candidates = sorted(
            (c for c in g.text_channels if c.name.casefold() in preferred),
            key=lambda c: preferred.index(c.name.casefold()),
        )
        if isinstance(command_channel, discord.TextChannel):
            candidates.append(command_channel)

    destination = next((c for c in candidates
                        if isinstance(c, discord.TextChannel)
                        and c.permissions_for(role).view_channel
                        and c.permissions_for(g.me).send_messages), None)
    if destination is None:
        logging.warning('New channel announcement skipped: no Viewer-visible destination')
        return 'No Viewer-visible announcement channel found; set ANNOUNCEMENT_CHANNEL_ID in .env'

    name = discord.utils.escape_markdown(handle)
    # Prevent hostile handles/formatting from producing extra Discord pings.
    text = (f'||<@&{VIEWER_ROLE_ID}>||\n\n'
            '# ✳️ NEW CHANNEL ALERT!\n\n'
            '# Hey everyone! 🎉\n\n'
            f"We've just added a brand-new channel: **{name}** 🔥\n\n"
            'Go check it out, explore the content, and don\'t forget to grab your channel access\n'
            f'<#{CHANNEL_ACCESS_ID}>\n\n'
            '**Enjoy the new channel and have fun!** 💚\n\n'
            f'🎬 **YouTube channel:** https://www.youtube.com/@{handle}\n\n'
            '✨ More channels and updates coming soon!')
    message = await destination.send(
        text,
        allowed_mentions=discord.AllowedMentions(everyone=False, users=False,
                                                  roles=[role], replied_user=False),
    )
    return message.jump_url

async def announce_youtuber_removal(g, handle, reason, command_channel=None):
    """Announce a deleted YouTuber channel using the same Viewer destination policy."""
    role = g.get_role(VIEWER_ROLE_ID)
    if role is None:
        return 'Viewer role not found'

    configured = os.getenv('ANNOUNCEMENT_CHANNEL_ID', '').strip()
    if configured:
        if not configured.isdecimal():
            return 'ANNOUNCEMENT_CHANNEL_ID is not a valid channel ID'
        destination = g.get_channel(int(configured))
        candidates = [destination] if destination else []
    else:
        preferred = ('announcements', 'announcement', 'updates', 'chat')
        candidates = sorted(
            (ch for ch in g.text_channels if ch.name.casefold() in preferred),
            key=lambda ch: preferred.index(ch.name.casefold()),
        )
        if isinstance(command_channel,discord.TextChannel):
            candidates.append(command_channel)
    destination = next(
        (ch for ch in candidates
         if isinstance(ch,discord.TextChannel)
         and ch.permissions_for(role).view_channel
         and ch.permissions_for(g.me).send_messages),
        None
    )
    if destination is None:
        return 'No Viewer-visible announcement channel found; set ANNOUNCEMENT_CHANNEL_ID in .env'

    safe_handle = discord.utils.escape_mentions(discord.utils.escape_markdown(handle))
    safe_reason = discord.utils.escape_mentions(discord.utils.escape_markdown(reason))
    content = (
        f'||<@&{VIEWER_ROLE_ID}>||\n\n'
        '# 📢 CHANNEL UPDATE!\n\n'
        'Hey everyone! 👋\n\n'
        f'We’ve removed the **{safe_handle}** channel from our server. 🗑️\n\n'
        f'**📝 Reason:** {safe_reason}\n\n'
        'This creator’s channel updates and notifications have now stopped.\n\n'
        'You can still explore our other creators and manage your channel access here:\n'
        f'<#{CHANNEL_ACCESS_ID}>\n\n'
        '**Thanks for understanding and being part of our community!** 💚\n\n'
        '✨ Stay tuned for more channels and updates!'
    )
    msg=await destination.send(
        content,
        allowed_mentions=discord.AllowedMentions(
            everyone=False,users=False,roles=[role],replied_user=False
        )
    )
    return msg.jump_url

async def register_youtuber(g, handle, command_channel=None):
    """Single registration path used by slash commands and approved requests."""
    handle=normalize_handle(handle)
    name=re.sub(r'[^a-z0-9-]','-',handle.lower())
    async with TRACK_LOCK:
        if (name in TRACKERS or name in ('w-youtube',CONFIG_NAME,'ixlol')
                or any(h.casefold()==handle.casefold() for h in TRACKERS.values())):
            raise ValueError('Creator already tracked or name reserved')
        async with aiohttp.ClientSession(timeout=aiohttp.ClientTimeout(total=30)) as session:
            await resolve_channel(session,handle)
        custom=find_creator_emoji(g,name,handle)
        if custom and emoji_identity(custom) not in {emoji_identity(e) for e in EMOJIS.values()}:
            emoji=str(custom)
        else:
            emoji=next((e for e in EXTRA_EMOJIS
                        if emoji_identity(e) not in {emoji_identity(x) for x in EMOJIS.values()}),None)
        if not emoji: raise ValueError('No unused reaction emoji available')
        TRACKERS[name]=handle; EMOJIS[name]=emoji
        try:
            await save_config(g)
        except Exception:
            TRACKERS.pop(name); EMOJIS.pop(name); raise
        await secure_trackers(g)
        await refresh_access(g)
    try:
        announcement=await announce_youtuber(g,handle,command_channel)
    except discord.HTTPException:
        logging.exception('Creator registered, but announcement failed: @%s',handle)
        announcement='announcement failed (see logs)'
    return name,announcement

async def import_creator_history(g,name):
    try:
        async with TRACK_LOCK:
            async with aiohttp.ClientSession(timeout=aiohttp.ClientTimeout(total=40)) as session:
                count=await archive_creator(g,name,session)
        logging.info('YouTube archive %s: %s video links imported',name,count)
        return count
    except Exception:
        logging.exception('Could not import YouTube history for %s',name)
        return None

@bot.tree.command(description='Add a YouTube creator and subscription channel')
async def add_youtuber(i:discord.Interaction,handle:str):
    await i.response.defer(ephemeral=True)
    name,announcement=await register_youtuber(i.guild,handle,i.channel)
    note=('Announcement: '+announcement if announcement.startswith('https://')
          else 'Announcement: '+announcement)
    await i.followup.send(f'Added @{TRACKERS[name]}.\n{note}\nImporting video history in the background; see host logs for completion.',ephemeral=True)
    # Full YouTube histories can take longer than Discord's interaction-token
    # lifetime. Never send a second interaction followup after the import.
    asyncio.create_task(import_creator_history(i.guild,name))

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
        role=existing_access_role(i.guild,name)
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
