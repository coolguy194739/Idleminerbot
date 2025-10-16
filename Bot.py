# bot.py
import os
import random
import sqlite3
import discord
from discord import app_commands
from discord.ext import commands, tasks
from datetime import datetime, timedelta

# ------------- CONFIG -------------
INTENTS = discord.Intents.default()
BOT = commands.Bot(command_prefix="!", intents=INTENTS)  # prefix won't be used
TREE = BOT.tree

DB_PATH = "game.db"

BASE_MINE = 10
CRATE_PRICE = 100
FLAPPY_CHANCE = 0.000001  # 0.0001% -> 1 in 1,000,000
FLAPPY_MULTIPLIER = 1000  # as requested

PICKAXE_BASE_COST = 200
AUTO_MINER_BASE_COST = 1000

DAILY_BASE = 100  # base daily reward
DAILY_COOLDOWN = 24 * 3600  # seconds

# Zones definition: (unlock_total_gems, multiplier)
ZONES = {
    "Cave": (0, 1.0),
    "Volcano": (10_000, 2.0),
    "Ice Cavern": (50_000, 4.0),
    "Galaxy Core": (500_000, 8.0)
}
DEFAULT_ZONE = "Cave"

# ------------- DB SETUP & MIGRATION -------------
conn = sqlite3.connect(DB_PATH, check_same_thread=False)
cur = conn.cursor()

# New full schema includes extra columns we'll use.
cur.execute("""
CREATE TABLE IF NOT EXISTS users(
    user_id INTEGER PRIMARY KEY,
    gems INTEGER DEFAULT 0,
    pickaxe_level INTEGER DEFAULT 1,
    auto_miner INTEGER DEFAULT 0,
    pets TEXT DEFAULT '',
    last_claim TEXT DEFAULT NULL,
    last_daily TEXT DEFAULT NULL,
    daily_streak INTEGER DEFAULT 0,
    zone TEXT DEFAULT 'Cave',
    prestige_count INTEGER DEFAULT 0,
    prestige_mult REAL DEFAULT 1.0,
    total_gems_earned INTEGER DEFAULT 0
)
""")
conn.commit()

# In case older table exists without columns, try to add them (safe-guard)
def try_add_column(col_def):
    try:
        cur.execute(f"ALTER TABLE users ADD COLUMN {col_def}")
        conn.commit()
    except Exception:
        pass  # column probably exists already

# columns that might be missing in older installs
try_add_column("last_daily TEXT DEFAULT NULL")
try_add_column("daily_streak INTEGER DEFAULT 0")
try_add_column("zone TEXT DEFAULT 'Cave'")
try_add_column("prestige_count INTEGER DEFAULT 0")
try_add_column("prestige_mult REAL DEFAULT 1.0")
try_add_column("total_gems_earned INTEGER DEFAULT 0")

# ---------- Pet Pools (kept names) ----------
COMMON_PETS = ["Rocky", "Pebble", "Shiny", "Dusty"]
RARE_PETS = ["Cryst", "Ruby", "Sapphire", "Glint"]
LEGENDARY_PETS = ["Obsidian", "Diamond", "Galaxy"]
SPECIAL_PET = "💸Flappy"

# ---------- Helper DB functions ----------
def get_user(uid):
    cur = conn.cursor()
    cur.execute("SELECT gems,pickaxe_level,auto_miner,pets,last_claim,last_daily,daily_streak,zone,prestige_count,prestige_mult,total_gems_earned FROM users WHERE user_id=?", (uid,))
    row = cur.fetchone()
    if not row:
        cur.execute("INSERT INTO users(user_id) VALUES (?)", (uid,))
        conn.commit()
        return {
            "gems": 0, "pickaxe_level": 1, "auto_miner": 0, "pets": [],
            "last_claim": None, "last_daily": None, "daily_streak": 0,
            "zone": DEFAULT_ZONE, "prestige_count": 0, "prestige_mult": 1.0,
            "total_gems_earned": 0
        }
    (gems, pickaxe, auto, pets, last_claim, last_daily, daily_streak, zone, prestige_count, prestige_mult, total_gems_earned) = row
    return {
        "gems": gems,
        "pickaxe_level": pickaxe,
        "auto_miner": auto,
        "pets": pets.split(",") if pets and pets.strip() else [],
        "last_claim": last_claim,
        "last_daily": last_daily,
        "daily_streak": daily_streak,
        "zone": zone or DEFAULT_ZONE,
        "prestige_count": prestige_count or 0,
        "prestige_mult": float(prestige_mult) if prestige_mult else 1.0,
        "total_gems_earned": total_gems_earned or 0
    }

def save_user(uid, **fields):
    if not fields:
        return
    q = ", ".join(f"{k}=?" for k in fields.keys())
    vals = list(fields.values()) + [uid]
    cur = conn.cursor()
    cur.execute(f"UPDATE users SET {q} WHERE user_id=?", vals)
    conn.commit()

# utility to add gems (and track total_gems_earned)
def add_gems(uid, amount):
    u = get_user(uid)
    new_gems = u["gems"] + amount
    new_total = u["total_gems_earned"] + amount
    save_user(uid, gems=new_gems, total_gems_earned=new_total)
    return new_gems

# ---------- Game Mechanics ----------
def calc_pet_multiplier(pets):
    multi = 1.0
    for p in pets:
        if p in COMMON_PETS:
            multi *= 1.1
        elif p in RARE_PETS:
            multi *= 1.5
        elif p in LEGENDARY_PETS:
            multi *= 2.0
        elif p == SPECIAL_PET:
            multi *= FLAPPY_MULTIPLIER
    return multi

def zone_multiplier(zone_name):
    return float(ZONES.get(zone_name, (0, 1.0))[1])

def mine(uid):
    u = get_user(uid)
    base = BASE_MINE * (1 + (u["pickaxe_level"] - 1) * 0.5)
    multi = calc_pet_multiplier(u["pets"]) * zone_multiplier(u["zone"]) * u["prestige_mult"]
    earned = int(base * multi)
    add_gems(uid, earned)
    return earned, get_user(uid)["gems"]

def open_crate(uid):
    u = get_user(uid)
    if u["gems"] < CRATE_PRICE:
        return None, "Not enough gems to open a crate."
    save_user(uid, gems=u["gems"] - CRATE_PRICE)
    if random.random() < FLAPPY_CHANCE:
        pets = u["pets"] + [SPECIAL_PET]
        save_user(uid, pets=",".join(pets))
        return SPECIAL_PET, f"💸 Incredible! You pulled **{SPECIAL_PET}** — 1000× mining multiplier applied!"
    pool = (["common"] * 3) + (["rare"] * 2) + (["legendary"] * 1)
    rarity = random.choice(pool)
    if rarity == "common":
        pet = random.choice(COMMON_PETS)
    elif rarity == "rare":
        pet = random.choice(RARE_PETS)
    else:
        pet = random.choice(LEGENDARY_PETS)
    pets = u["pets"] + [pet]
    save_user(uid, pets=",".join(pets))
    return pet, f"You pulled a **{rarity.title()} Pet** → **{pet}**!"

def upgrade_pickaxe(uid):
    u = get_user(uid)
    cost = PICKAXE_BASE_COST * u["pickaxe_level"]
    if u["gems"] < cost:
        return False, f"Need {cost} gems to upgrade (you have {u['gems']})."
    save_user(uid, gems=u["gems"] - cost, pickaxe_level=u["pickaxe_level"] + 1)
    return True, f"Pickaxe upgraded to level {u['pickaxe_level'] + 1}."

def buy_auto_miner(uid):
    u = get_user(uid)
    cost = AUTO_MINER_BASE_COST * (u["auto_miner"] + 1)
    if u["gems"] < cost:
        return False, f"Need {cost} gems to buy Auto Miner level {u['auto_miner'] + 1}."
    save_user(uid, gems=u["gems"] - cost, auto_miner=u["auto_miner"] + 1)
    return True, f"Auto Miner level {u['auto_miner'] + 1} purchased."

# ---------- Daily Reward ----------
def can_claim_daily(u):
    if not u["last_daily"]:
        return True, None
    last = datetime.fromisoformat(u["last_daily"])
    now = datetime.utcnow()
    diff = (now - last).total_seconds()
    if diff >= DAILY_COOLDOWN:
        return True, None
    else:
        return False, DAILY_COOLDOWN - diff

def claim_daily(uid):
    u = get_user(uid)
    can_claim, wait = can_claim_daily(u)
    if not can_claim:
        return False, f"Daily on cooldown. Try again in {int(wait)} seconds."
    now = datetime.utcnow()
    # streak logic: if last within 48h and >=24h then streak+1, else reset
    streak = u["daily_streak"] or 0
    if u["last_daily"]:
        last = datetime.fromisoformat(u["last_daily"])
        since = (now - last).total_seconds()
        if 24 * 3600 <= since <= 48 * 3600:
            streak += 1
        else:
            streak = 1
    else:
        streak = 1
    # reward scales: base + pickaxe*10 then *zone * prestige * pet multi * streak multiplier
    base_reward = DAILY_BASE + (u["pickaxe_level"] * 10)
    reward = int(base_reward * zone_multiplier(u["zone"]) * u["prestige_mult"] * calc_pet_multiplier(u["pets"]) * (1 + (streak - 1) * 0.1))
    add_gems(uid, reward)
    save_user(uid, last_daily=now.isoformat(), daily_streak=streak)
    return True, (reward, streak)

# ---------- Prestige ----------
PRESTIGE_REQ = 1_000_000  # total gems earned required to prestige
PRESTIGE_MULT = 1.5       # multiplicative per prestige

def can_prestige(uid):
    u = get_user(uid)
    return u["total_gems_earned"] >= PRESTIGE_REQ

def do_prestige(uid):
    u = get_user(uid)
    if not can_prestige(uid):
        return False, f"You need {PRESTIGE_REQ} total gems earned to prestige (you have {u['total_gems_earned']})."
    # Increase prestige_count and prestige_mult (multiplicative)
    new_count = u["prestige_count"] + 1
    new_mult = u["prestige_mult"] * PRESTIGE_MULT
    # Reset progress: gems, pickaxe, auto_miner, zone -> default; keep pets and total_gems_earned (optionally reset total_gems_earned? We'll keep it for unlock history)
    save_user(uid,
              gems=0,
              pickaxe_level=1,
              auto_miner=0,
              zone=DEFAULT_ZONE,
              prestige_count=new_count,
              prestige_mult=new_mult)
    return True, (new_count, new_mult)

# ---------- Embeds & Views (UI) ----------
def game_embed(uid):
    u = get_user(uid)
    em = discord.Embed(title="⛏️ Gem Mining Idle", color=discord.Color.gold())
    em.add_field(name="💎 Gems", value=str(u["gems"]), inline=True)
    em.add_field(name="⛏️ Pickaxe", value=f"Level {u['pickaxe_level']}", inline=True)
    em.add_field(name="🤖 Auto Miner", value=f"Level {u['auto_miner']}", inline=True)
    em.add_field(name="🗺️ Zone", value=f"{u['zone']} (×{zone_multiplier(u['zone'])})", inline=True)
    em.add_field(name="🔰 Prestige", value=f"{u['prestige_count']} — ×{u['prestige_mult']:.2f}", inline=True)
    em.add_field(name="🐾 Pets", value=", ".join(u["pets"]) if u["pets"] else "None", inline=False)
    em.set_footer(text=f"Crate: 3×Common, 2×Rare, 1×Legendary + 0.0001% for 💸Flappy (1000×). /daily, /zone, /prestige")
    return em

class GameView(discord.ui.View):
    def __init__(self, user_id: int):
        super().__init__(timeout=None)
        self.user_id = user_id

    async def interaction_check(self, inter: discord.Interaction) -> bool:
        if inter.user.id != self.user_id:
            await inter.response.send_message("This panel isn't for you — run /game to open your own.", ephemeral=True)
            return False
        return True

    @discord.ui.button(label="Mine", style=discord.ButtonStyle.primary, custom_id="mine_btn")
    async def mine_btn(self, inter: discord.Interaction, btn: discord.ui.Button):
        await inter.response.defer(thinking=True)
        earned, total = mine(inter.user.id)
        em = discord.Embed(title="⛏️ You mined!", description=f"+{earned} gems\nTotal: {total}", color=discord.Color.blue())
        await inter.followup.send(embed=em, ephemeral=True)

    @discord.ui.button(label=f"Open Crate ({CRATE_PRICE})", style=discord.ButtonStyle.secondary, custom_id="crate_btn")
    async def crate_btn(self, inter: discord.Interaction, btn: discord.ui.Button):
        await inter.response.defer(thinking=True)
        pet, msg = open_crate(inter.user.id)
        if not pet:
            await inter.followup.send(msg, ephemeral=True)
            return
        em = discord.Embed(title="📦 Crate Opened!", description=msg, color=discord.Color.gold())
        await inter.followup.send(embed=em, ephemeral=True)

    @discord.ui.button(label="Shop", style=discord.ButtonStyle.success, custom_id="shop_btn")
    async def shop_btn(self, inter: discord.Interaction, btn: discord.ui.Button):
        await inter.response.send_message(embed=shop_embed(inter.user.id), view=ShopView(inter.user.id), ephemeral=True)

    @discord.ui.button(label="Claim Passive", style=discord.ButtonStyle.secondary, custom_id="claim_btn")
    async def claim_btn(self, inter: discord.Interaction, btn: discord.ui.Button):
        await inter.response.defer(thinking=True)
        earned, msg = claim_passive(inter.user.id)
        em = discord.Embed(title="⏳ Passive Claim", description=msg, color=discord.Color.green())
        if earned:
            em.add_field(name="Gems received", value=str(earned))
            em.add_field(name="Total gems", value=str(get_user(inter.user.id)["gems"]))
        await inter.followup.send(embed=em, ephemeral=True)

def shop_embed(uid):
    u = get_user(uid)
    pick_cost = PICKAXE_BASE_COST * u["pickaxe_level"]
    auto_cost = AUTO_MINER_BASE_COST * (u["auto_miner"] + 1)
    em = discord.Embed(title="🛒 Shop", color=discord.Color.blurple())
    em.add_field(name=f"Upgrade Pickaxe (lv {u['pickaxe_level']})", value=f"Cost: {pick_cost} gems", inline=False)
    em.add_field(name=f"Buy Auto Miner (lv {u['auto_miner']})", value=f"Cost: {auto_cost} gems", inline=False)
    em.set_footer(text=f"You have {u['gems']} gems.")
    return em

class ShopView(discord.ui.View):
    def __init__(self, uid):
        super().__init__(timeout=60)
        self.uid = uid

    async def interaction_check(self, inter):
        if inter.user.id != self.uid:
            await inter.response.send_message("This shop isn't for you.", ephemeral=True)
            return False
        return True

    @discord.ui.button(label="Upgrade Pickaxe", style=discord.ButtonStyle.primary)
    async def pickaxe(self, inter: discord.Interaction, btn: discord.ui.Button):
        ok, msg = upgrade_pickaxe(inter.user.id)
        col = discord.Color.green() if ok else discord.Color.red()
        await inter.response.send_message(embed=discord.Embed(title="Pickaxe", description=msg, color=col), ephemeral=True)

    @discord.ui.button(label="Buy Auto Miner", style=discord.ButtonStyle.primary)
    async def auto(self, inter: discord.Interaction, btn: discord.ui.Button):
        ok, msg = buy_auto_miner(inter.user.id)
        col = discord.Color.green() if ok else discord.Color.red()
        await inter.response.send_message(embed=discord.Embed(title="Auto Miner", description=msg, color=col), ephemeral=True)

# Passive claim: calculates offline earnings based on auto_miner minutes elapsed
def claim_passive(uid):
    u = get_user(uid)
    now = datetime.utcnow()
    if u["last_claim"]:
        last = datetime.fromisoformat(u["last_claim"])
    else:
        last = now
    delta = now - last
    minutes = int(delta.total_seconds() // 60)
    rate_per_min = u["auto_miner"] * 5  # 5 gems per miner per minute
    earned = minutes * rate_per_min
    if earned > 0:
        add_gems(uid, earned)
        save_user(uid, last_claim=now.isoformat())
        return earned, f"Claimed {earned} gems from Auto Miner (inactive for {minutes} minutes)."
    else:
        save_user(uid, last_claim=now.isoformat())
        return 0, "No passive gems to claim yet."

# ---------- Zone UI (embed + buttons) ----------
class ZoneView(discord.ui.View):
    def __init__(self, uid):
        super().__init__(timeout=60)
        self.uid = uid

    async def interaction_check(self, inter):
        if inter.user.id != self.uid:
            await inter.response.send_message("This panel isn't for you.", ephemeral=True)
            return False
        return True

    @discord.ui.button(label="Travel / Unlock Zone", style=discord.ButtonStyle.primary)
    async def travel(self, inter: discord.Interaction, btn: discord.ui.Button):
        u = get_user(inter.user.id)
        # show a selection of zones user can travel to (if unlocked)
        choices = []
        for name, (req, mult) in ZONES.items():
            unlocked = u["total_gems_earned"] >= req
            choices.append((name, unlocked, req, mult))
        lines = []
        for name, unlocked, req, mult in choices:
            marker = "✅" if unlocked else "🔒"
            lines.append(f"{marker} **{name}** — Requires {req} total gems — ×{mult}")
        desc = "\n".join(lines)
        em = discord.Embed(title="Zones", description=desc, color=discord.Color.teal())
        em.set_footer(text="Click the buttons below to travel to an unlocked zone.")
        await inter.response.send_message(embed=em, view=ZoneTravelView(inter.user.id), ephemeral=True)

class ZoneTravelView(discord.ui.View):
    def __init__(self, uid):
        super().__init__(timeout=60)
        self.uid = uid
        # create dynamic buttons for each unlocked zone
        u = get_user(uid)
        for name, (req, mult) in ZONES.items():
            if u["total_gems_earned"] >= req:
                # add a custom button for this zone
                self.add_item(ZoneButton(name))

    async def interaction_check(self, inter):
        return inter.user.id == self.children[0].custom_id.split("|")[1] if self.children else True

class ZoneButton(discord.ui.Button):
    def __init__(self, zone_name):
        super().__init__(label=f"Travel to {zone_name}", style=discord.ButtonStyle.secondary)
        self.zone_name = zone_name

    async def callback(self, inter: discord.Interaction):
        uid = inter.user.id
        u = get_user(uid)
        # ensure unlocked
        req = ZONES[self.zone_name][0]
        if u["total_gems_earned"] < req:
            await inter.response.send_message(f"You haven't unlocked {self.zone_name} yet.", ephemeral=True)
            return
        save_user(uid, zone=self.zone_name)
        await inter.response.send_message(f"You traveled to **{self.zone_name}**! Mining multiplier is now ×{zone_multiplier(self.zone_name)}.", ephemeral=True)

# ---------- Slash Commands ----------
@TREE.command(name="game", description="Open your mining panel.")
async def game_cmd(inter: discord.Interaction):
    create_user = get_user(inter.user.id)  # ensure user exists
    em = game_embed(inter.user.id)
    await inter.response.send_message(embed=em, view=GameView(inter.user.id))

@TREE.command(name="profile", description="Show your player profile.")
async def profile(inter: discord.Interaction, member: discord.Member = None):
    m = member or inter.user
    u = get_user(m.id)
    em = discord.Embed(title=f"{m.name}'s Profile", color=discord.Color.purple())
    em.add_field(name="💎 Gems", value=u["gems"])
    em.add_field(name="⛏️ Pickaxe", value=u["pickaxe_level"])
    em.add_field(name="🤖 Auto Miner", value=u["auto_miner"])
    em.add_field(name="🗺️ Zone", value=f"{u['zone']} (×{zone_multiplier(u['zone'])})")
    em.add_field(name="🔰 Prestige", value=f"{u['prestige_count']} — ×{u['prestige_mult']:.2f}")
    em.add_field(name="🐾 Pets", value=", ".join(u["pets"]) if u["pets"] else "None", inline=False)
    em.set_footer(text=f"Total Gems Earned: {u['total_gems_earned']}")
    await inter.response.send_message(embed=em)

@TREE.command(name="inventory", description="View your pets.")
async def inventory(inter: discord.Interaction):
    u = get_user(inter.user.id)
    pets = u["pets"]
    if not pets:
        await inter.response.send_message("You have no pets yet. Open crates to get pets!", ephemeral=True)
        return
    counts = {}
    for p in pets:
        counts[p] = counts.get(p, 0) + 1
    desc = "\n".join(f"{p} ×{c}" for p, c in counts.items())
    em = discord.Embed(title=f"{inter.user.name}'s Pets", description=desc, color=discord.Color.teal())
    await inter.response.send_message(embed=em, ephemeral=True)

@TREE.command(name="leaderboard", description="Show top players by gems.")
async def leaderboard(inter: discord.Interaction):
    cur = conn.cursor()
    cur.execute("SELECT user_id,gems FROM users ORDER BY gems DESC LIMIT 10")
    rows = cur.fetchall()
    desc = ""
    for i, (uid, gems) in enumerate(rows, 1):
        try:
            user = await BOT.fetch_user(uid)
            name = user.name
        except Exception:
            name = f"User {uid}"
        desc += f"**{i}.** {name} — {gems} 💎\n"
    em = discord.Embed(title="🏆 Leaderboard", description=desc or "No players yet.", color=discord.Color.orange())
    await inter.response.send_message(embed=em)

@TREE.command(name="help", description="Show help.")
async def help_cmd(inter: discord.Interaction):
    em = discord.Embed(title="🪨 Mining Idle Bot — Help", color=discord.Color.blurple())
    em.add_field(name="/game", value="Open interactive panel (buttons: Mine, Crate, Shop, Claim Passive).", inline=False)
    em.add_field(name="/daily", value="Claim a daily reward (24h cooldown).", inline=False)
    em.add_field(name="/zone", value="View/unlock/travel to zones that increase mining power.", inline=False)
    em.add_field(name="/prestige", value="Rebirth for a permanent multiplier (keeps pets) — need 1,000,000 total gems earned.", inline=False)
    em.add_field(name="/inventory /profile /leaderboard", value="View pets, stats and top players.", inline=False)
    await inter.response.send_message(embed=em, ephemeral=True)

# daily
@TREE.command(name="daily", description="Claim your daily reward.")
async def daily(inter: discord.Interaction):
    ok, data = claim_daily(inter.user.id)
    if not ok:
        await inter.response.send_message(data, ephemeral=True)
        return
    reward, streak = data
    em = discord.Embed(title="📅 Daily Reward", description=f"You claimed **{reward}** gems!", color=discord.Color.green())
    em.add_field(name="Streak", value=f"{streak} day(s)", inline=True)
    em.add_field(name="Total Gems", value=str(get_user(inter.user.id)["gems"]), inline=True)
    await inter.response.send_message(embed=em, ephemeral=True)

# zone (opens embed with buttons)
@TREE.command(name="zone", description="View and travel between zones.")
async def zone_cmd(inter: discord.Interaction):
    u = get_user(inter.user.id)
    em = discord.Embed(title="🗺️ Zones", color=discord.Color.teal())
    lines = []
    for name, (req, mult) in ZONES.items():
        unlocked = u["total_gems_earned"] >= req
        mark = "✅" if unlocked else "🔒"
        lines.append(f"{mark} **{name}** — Requires {req} total gems — ×{mult}")
    em.description = "\n".join(lines)
    em.set_footer(text=f"Current: {u['zone']} (×{zone_multiplier(u['zone'])}) — Total Gems Earned: {u['total_gems_earned']}")
    await inter.response.send_message(embed=em, view=ZoneView(inter.user.id), ephemeral=True)

# prestige
@TREE.command(name="prestige", description="Rebirth for permanent multiplier (keeps pets).")
async def prestige_cmd(inter: discord.Interaction):
    u = get_user(inter.user.id)
    if not can_prestige(inter.user.id):
        await inter.response.send_message(f"You need {PRESTIGE_REQ} total gems earned to prestige (you have {u['total_gems_earned']}).", ephemeral=True)
        return
    # confirm via ephemeral ephemeral button view
    view = ConfirmPrestigeView(inter.user.id)
    em = discord.Embed(title="🔰 Prestige", description=f"Prestige will reset gems, pickaxe, auto miner, and zone. Pets are kept. Each prestige multiplies future earnings by ×{PRESTIGE_MULT} (stacks). Proceed?", color=discord.Color.orange())
    em.add_field(name="Requirement", value=f"{PRESTIGE_REQ} total gems earned")
    em.add_field(name="Current Prestige", value=f"{u['prestige_count']} — ×{u['prestige_mult']:.2f}")
    await inter.response.send_message(embed=em, view=view, ephemeral=True)

class ConfirmPrestigeView(discord.ui.View):
    def __init__(self, uid):
        super().__init__(timeout=60)
        self.uid = uid

    async def interaction_check(self, inter):
        if inter.user.id != self.uid:
            await inter.response.send_message("This confirmation isn't for you.", ephemeral=True)
            return False
        return True

    @discord.ui.button(label="Confirm Prestige", style=discord.ButtonStyle.danger)
    async def confirm(self, inter: discord.Interaction, btn: discord.ui.Button):
        ok, data = do_prestige(inter.user.id)
        if not ok:
            await inter.response.send_message(data, ephemeral=True)
            return
        new_count, new_mult = data
        em = discord.Embed(title="🔰 Prestige Complete", description=f"Prestige #{new_count} complete! New multiplier: ×{new_mult:.2f}", color=discord.Color.green())
        await inter.response.send_message(embed=em, ephemeral=True)

    @discord.ui.button(label="Cancel", style=discord.ButtonStyle.secondary)
    async def cancel(self, inter: discord.Interaction, btn: discord.ui.Button):
        await inter.response.send_message("Prestige canceled.", ephemeral=True)
        self.stop()

# ---------- Background passive award (light) ----------
@tasks.loop(minutes=5)
async def passive_award():
    cur = conn.cursor()
    cur.execute("SELECT user_id,auto_miner,gems FROM users WHERE auto_miner > 0")
    rows = cur.fetchall()
    for uid, auto, gems in rows:
        add = auto * 5  # per 5 minutes
        save_user(uid, gems=gems + add)

# ---------- Events ----------
@BOT.event
async def on_ready():
    try:
        await TREE.sync()
    except Exception:
        pass
    passive_award.start()
    print(f"Bot ready: {BOT.user} (id: {BOT.user.id})")

# ---------- Run ----------
if __name__ == "__main__":
    token = os.environ.get("DISCORD_TOKEN")
    if not token:
        print("Set DISCORD_TOKEN in your environment as DISCORD_TOKEN")
    else:
        BOT.run(token)
 bot.run(os.getenv("TOKEN"))     
