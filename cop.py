# royal_market.py — Complete Medieval Economy & Battle Bot
# Version: 2.0 - Stable for Render.com
# All systems functional: Economy, Marketplace, Battle System

import os
import random
import sqlite3
import discord
from discord.ext import commands, tasks
from dotenv import load_dotenv
from datetime import timedelta, datetime as dt, timezone
from discord.utils import utcnow
from enum import Enum
import asyncio
from aiohttp import web
import threading

# ========== CONFIGURATION ==========
load_dotenv()
TOKEN = os.getenv("DISCORD_TOKEN")
PREFIX = os.getenv("PREFIX", "!")
DB_NAME = "royal_market.db"
DEBT_INTEREST_RATE = 0.02  # 2% daily
DAYS_BEFORE_PRISON = 3
PRISON_ROLE_NAME = "Debtor"
PORT = int(os.environ.get("PORT", 8080))

# ========== BOT SETUP ==========
intents = discord.Intents.default()
intents.members = True
intents.message_content = True
intents.guilds = True
bot = commands.Bot(command_prefix=PREFIX, intents=intents, help_command=None)

# ========== DATABASE FUNCTIONS ==========
def init_db():
    """Initialize all database tables"""
    with sqlite3.connect(DB_NAME) as db:
        # Economy tables
        db.execute("""
        CREATE TABLE IF NOT EXISTS economy (
            user_id INTEGER PRIMARY KEY,
            gold INTEGER DEFAULT 0,
            silver INTEGER DEFAULT 0,
            copper INTEGER DEFAULT 0,
            debt INTEGER DEFAULT 0,
            debt_since TEXT,
            last_updated TEXT
        )""")

        db.execute("""
        CREATE TABLE IF NOT EXISTS inventory (
            user_id INTEGER,
            item TEXT,
            quantity INTEGER DEFAULT 1,
            PRIMARY KEY (user_id, item)
        )""")

        db.execute("""
        CREATE TABLE IF NOT EXISTS cooldowns (
            user_id INTEGER PRIMARY KEY,
            last_labour TEXT,
            last_daily TEXT,
            last_gamble TEXT,
            last_slots TEXT,
            last_coinflip TEXT,
            last_battle TEXT,
            last_challenge TEXT
        )""")

        db.execute("""
        CREATE TABLE IF NOT EXISTS guild_config (
            guild_id INTEGER PRIMARY KEY,
            market_channel INTEGER,
            battle_roles TEXT,
            debt_notifications INTEGER DEFAULT 1
        )""")

        db.execute("""
        CREATE TABLE IF NOT EXISTS battle_stats (
            user_id INTEGER PRIMARY KEY,
            wins INTEGER DEFAULT 0,
            losses INTEGER DEFAULT 0,
            draws INTEGER DEFAULT 0,
            total_damage INTEGER DEFAULT 0,
            duels_fought INTEGER DEFAULT 0,
            last_duel TEXT
        )""")

        db.execute("""
        CREATE TABLE IF NOT EXISTS active_battles (
            battle_id TEXT PRIMARY KEY,
            challenger_id INTEGER,
            opponent_id INTEGER,
            guild_id INTEGER,
            channel_id INTEGER,
            battle_data TEXT,
            created_at TEXT,
            expires_at TEXT
        )""")

        db.commit()
        print("✅ Database initialized successfully")

# ========== ECONOMY FUNCTIONS ==========
def get_user_balance(user_id):
    """Get user's coin balance"""
    with sqlite3.connect(DB_NAME) as db:
        row = db.execute(
            "SELECT gold, silver, copper, debt, debt_since FROM economy WHERE user_id = ?",
            (user_id,)
        ).fetchone()

        if row:
            return {
                "gold": row[0],
                "silver": row[1],
                "copper": row[2],
                "debt": row[3],
                "debt_since": row[4]
            }
        else:
            # New user - start with 10 silver, 500 copper
            db.execute(
                "INSERT INTO economy (user_id, silver, copper, last_updated) VALUES (?, ?, ?, ?)",
                (user_id, 10, 500, utcnow().isoformat())
            )
            db.commit()
            return {
                "gold": 0,
                "silver": 10,
                "copper": 500,
                "debt": 0,
                "debt_since": None
            }

def update_user_balance(user_id, gold=0, silver=0, copper=0):
    """Update user's coin balance"""
    balance = get_user_balance(user_id)

    # Convert everything to copper for calculation
    total_copper = (
        (balance["gold"] + gold) * 10000 +
        (balance["silver"] + silver) * 100 +
        (balance["copper"] + copper)
    )

    # Handle debt if any
    debt = balance["debt"]
    if debt > 0 and total_copper > 0:
        # Pay off debt first
        if total_copper >= debt:
            total_copper -= debt
            debt = 0
        else:
            debt -= total_copper
            total_copper = 0

    # Convert back to gold/silver/copper
    new_gold = total_copper // 10000
    total_copper %= 10000
    new_silver = total_copper // 100
    new_copper = total_copper % 100

    # Apply caps
    new_gold = min(999, max(0, new_gold))
    new_silver = min(999, max(0, new_silver))
    new_copper = min(999, max(0, new_copper))

    # Update debt if needed
    debt_since = None if debt == 0 else (balance["debt_since"] or utcnow().isoformat())

    with sqlite3.connect(DB_NAME) as db:
        db.execute("""
            INSERT OR REPLACE INTO economy
            (user_id, gold, silver, copper, debt, debt_since, last_updated)
            VALUES (?, ?, ?, ?, ?, ?, ?)
        """, (user_id, new_gold, new_silver, new_copper, debt, debt_since, utcnow().isoformat()))
        db.commit()

    return {
        "gold": new_gold,
        "silver": new_silver,
        "copper": new_copper,
        "debt": debt,
        "debt_since": debt_since
    }

def add_coins(user_id, gold=0, silver=0, copper=0):
    """Add coins to user's balance"""
    return update_user_balance(user_id, gold, silver, copper)

def remove_coins(user_id, gold=0, silver=0, copper=0):
    """Remove coins from user's balance"""
    return update_user_balance(user_id, -gold, -silver, -copper)

def transfer_coins(from_id, to_id, copper_amount):
    """Transfer coins between users"""
    from_balance = get_user_balance(from_id)

    if from_balance["copper"] < copper_amount:
        return False, "Insufficient funds"

    # Remove from sender
    remove_coins(from_id, copper=copper_amount)

    # Add to receiver
    add_coins(to_id, copper=copper_amount)

    return True, "Transfer successful"

# ========== INVENTORY FUNCTIONS ==========
def get_inventory(user_id):
    """Get user's inventory"""
    with sqlite3.connect(DB_NAME) as db:
        rows = db.execute(
            "SELECT item, quantity FROM inventory WHERE user_id = ?",
            (user_id,)
        ).fetchall()

        return {item: quantity for item, quantity in rows}

def add_to_inventory(user_id, item_name, quantity=1):
    """Add item to user's inventory"""
    with sqlite3.connect(DB_NAME) as db:
        # Check if item already exists
        existing = db.execute(
            "SELECT quantity FROM inventory WHERE user_id = ? AND item = ?",
            (user_id, item_name)
        ).fetchone()

        if existing:
            new_quantity = existing[0] + quantity
            db.execute(
                "UPDATE inventory SET quantity = ? WHERE user_id = ? AND item = ?",
                (new_quantity, user_id, item_name)
            )
        else:
            db.execute(
                "INSERT INTO inventory (user_id, item, quantity) VALUES (?, ?, ?)",
                (user_id, item_name, quantity)
            )
        db.commit()

def remove_from_inventory(user_id, item_name, quantity=1):
    """Remove item from user's inventory"""
    with sqlite3.connect(DB_NAME) as db:
        # Check if item exists and has enough quantity
        existing = db.execute(
            "SELECT quantity FROM inventory WHERE user_id = ? AND item = ?",
            (user_id, item_name)
        ).fetchone()

        if not existing:
            return False

        if existing[0] < quantity:
            return False

        new_quantity = existing[0] - quantity

        if new_quantity <= 0:
            db.execute(
                "DELETE FROM inventory WHERE user_id = ? AND item = ?",
                (user_id, item_name)
            )
        else:
            db.execute(
                "UPDATE inventory SET quantity = ? WHERE user_id = ? AND item = ?",
                (new_quantity, user_id, item_name)
            )

        db.commit()
        return True

def has_item(user_id, item_name, quantity=1):
    """Check if user has item(s)"""
    inventory = get_inventory(user_id)
    return item_name in inventory and inventory[item_name] >= quantity

# ========== COOLDOWN FUNCTIONS ==========
def get_cooldown(user_id, action_type):
    """Get user's cooldown for an action"""
    with sqlite3.connect(DB_NAME) as db:
        row = db.execute(
            f"SELECT last_{action_type} FROM cooldowns WHERE user_id = ?",
            (user_id,)
        ).fetchone()

        if row and row[0]:
            return dt.fromisoformat(row[0]).replace(tzinfo=timezone.utc)
        return None

def set_cooldown(user_id, action_type):
    """Set user's cooldown for an action"""
    with sqlite3.connect(DB_NAME) as db:
        db.execute(f"""
            INSERT OR REPLACE INTO cooldowns (user_id, last_{action_type})
            VALUES (?, ?)
        """, (user_id, utcnow().isoformat()))
        db.commit()

def check_cooldown(user_id, action_type, cooldown_time):
    """Check if user is on cooldown and return remaining time if so"""
    last_time = get_cooldown(user_id, action_type)
    if not last_time:
        return None

    elapsed = utcnow() - last_time
    if elapsed < cooldown_time:
        return cooldown_time - elapsed
    return None

# ========== BATTLE SYSTEM FUNCTIONS ==========
def get_battle_roles(guild_id):
    """Get battle roles for a guild"""
    with sqlite3.connect(DB_NAME) as db:
        row = db.execute(
            "SELECT battle_roles FROM guild_config WHERE guild_id = ?",
            (guild_id,)
        ).fetchone()

        if row and row[0]:
            return [int(role_id) for role_id in row[0].split(",") if role_id.strip()]
        return []

def set_battle_roles(guild_id, role_ids):
    """Set battle roles for a guild"""
    role_str = ",".join(str(role_id) for role_id in role_ids)
    with sqlite3.connect(DB_NAME) as db:
        db.execute("""
            INSERT OR REPLACE INTO guild_config (guild_id, battle_roles)
            VALUES (?, ?)
        """, (guild_id, role_str))
        db.commit()

def can_user_battle(user, guild):
    """Check if user can participate in battles"""
    battle_roles = get_battle_roles(guild.id)
    if not battle_roles:
        return False

    user_roles = [role.id for role in user.roles]
    return any(role_id in user_roles for role_id in battle_roles)

def get_battle_hierarchy(guild):
    """Get battle roles in hierarchical order"""
    battle_roles = get_battle_roles(guild.id)
    if not battle_roles:
        return []

    # Get role objects and sort by position (highest first)
    roles = [guild.get_role(role_id) for role_id in battle_roles if guild.get_role(role_id)]
    roles.sort(key=lambda r: r.position, reverse=True)
    return roles

def update_battle_stats(user_id, won=False, lost=False, draw=False, damage=0):
    """Update user's battle statistics"""
    with sqlite3.connect(DB_NAME) as db:
        # Get current stats
        row = db.execute(
            "SELECT wins, losses, draws, total_damage, duels_fought FROM battle_stats WHERE user_id = ?",
            (user_id,)
        ).fetchone()

        if row:
            wins, losses, draws, total_damage, duels_fought = row
            wins = wins + 1 if won else wins
            losses = losses + 1 if lost else losses
            draws = draws + 1 if draw else draws
            total_damage += damage
            duels_fought += 1

            db.execute("""
                UPDATE battle_stats
                SET wins = ?, losses = ?, draws = ?, total_damage = ?, duels_fought = ?, last_duel = ?
                WHERE user_id = ?
            """, (wins, losses, draws, total_damage, duels_fought, utcnow().isoformat(), user_id))
        else:
            # New user stats
            wins = 1 if won else 0
            losses = 1 if lost else 0
            draws = 1 if draw else 0
            duels_fought = 1

            db.execute("""
                INSERT INTO battle_stats
                (user_id, wins, losses, draws, total_damage, duels_fought, last_duel)
                VALUES (?, ?, ?, ?, ?, ?, ?)
            """, (user_id, wins, losses, draws, damage, duels_fought, utcnow().isoformat()))

        db.commit()

def get_battle_stats(user_id):
    """Get user's battle statistics"""
    with sqlite3.connect(DB_NAME) as db:
        row = db.execute(
            "SELECT wins, losses, draws, total_damage, duels_fought FROM battle_stats WHERE user_id = ?",
            (user_id,)
        ).fetchone()

        if row:
            wins, losses, draws, total_damage, duels_fought = row
            total_fights = wins + losses + draws

            if total_fights > 0:
                win_rate = (wins / total_fights) * 100
                avg_damage = total_damage / total_fights
            else:
                win_rate = 0.0
                avg_damage = 0.0

            return {
                "wins": wins,
                "losses": losses,
                "draws": draws,
                "total_damage": total_damage,
                "duels_fought": duels_fought,
                "win_rate": round(win_rate, 1),
                "avg_damage": round(avg_damage, 1),
                "total_fights": total_fights
            }

        return {
            "wins": 0,
            "losses": 0,
            "draws": 0,
            "total_damage": 0,
            "duels_fought": 0,
            "win_rate": 0.0,
            "avg_damage": 0.0,
            "total_fights": 0
        }

# ========== MARKET ITEMS ==========
MARKET_ITEMS = {
    # Weapons
    "dagger": {
        "name": "Dagger",
        "price": {"gold": 0, "silver": 25, "copper": 0},
        "description": "A small, concealable blade perfect for close combat.",
        "type": "weapon",
        "battle_effect": "increases_dodge_chance"
    },
    "shortsword": {
        "name": "Shortsword",
        "price": {"gold": 0, "silver": 50, "copper": 0},
        "description": "A balanced sword suitable for most combat situations.",
        "type": "weapon",
        "battle_effect": "balanced_damage"
    },
    "longbow": {
        "name": "Longbow",
        "price": {"gold": 0, "silver": 40, "copper": 0},
        "description": "A yew bow capable of striking from a distance.",
        "type": "weapon",
        "battle_effect": "first_strike_advantage"
    },
    "battleaxe": {
        "name": "Battleaxe",
        "price": {"gold": 0, "silver": 75, "copper": 0},
        "description": "A heavy axe that delivers devastating blows.",
        "type": "weapon",
        "battle_effect": "high_damage"
    },
    "warhammer": {
        "name": "Warhammer",
        "price": {"gold": 0, "silver": 65, "copper": 0},
        "description": "A crushing weapon that can bypass armor.",
        "type": "weapon",
        "battle_effect": "armor_piercing"
    },

    # Armor
    "leather_armor": {
        "name": "Leather Armor",
        "price": {"gold": 0, "silver": 45, "copper": 0},
        "description": "Light leather protection for mobility.",
        "type": "armor",
        "battle_effect": "defense_boost"
    },
    "chainmail": {
        "name": "Chainmail",
        "price": {"gold": 0, "silver": 90, "copper": 0},
        "description": "Interlocking metal rings for good protection.",
        "type": "armor",
        "battle_effect": "defense_boost"
    },
    "plate_armor": {
        "name": "Plate Armor",
        "price": {"gold": 2, "silver": 0, "copper": 0},
        "description": "Full steel plate armor for maximum protection.",
        "type": "armor",
        "battle_effect": "defense_boost"
    },
    "shield": {
        "name": "Shield",
        "price": {"gold": 0, "silver": 30, "copper": 0},
        "description": "A wooden shield with iron boss for blocking.",
        "type": "armor",
        "battle_effect": "block_bonus"
    },

    # Potions
    "healing_potion": {
        "name": "Healing Potion",
        "price": {"gold": 0, "silver": 15, "copper": 0},
        "description": "Restores health during battle.",
        "type": "potion",
        "battle_effect": "healing"
    },
    "mana_potion": {
        "name": "Mana Potion",
        "price": {"gold": 0, "silver": 20, "copper": 0},
        "description": "Restores magical energy.",
        "type": "potion",
        "battle_effect": "energy_restore"
    },

    # Food & Drink
    "bread": {
        "name": "Bread",
        "price": {"gold": 0, "silver": 0, "copper": 5},
        "description": "A hearty loaf of bread.",
        "type": "food",
        "battle_effect": "small_heal"
    },
    "ale": {
        "name": "Ale",
        "price": {"gold": 0, "silver": 0, "copper": 12},
        "description": "A tankard of foaming ale.",
        "type": "drink",
        "battle_effect": "morale_boost"
    },
    "cheese": {
        "name": "Cheese",
        "price": {"gold": 0, "silver": 0, "copper": 8},
        "description": "A wheel of aged cheese.",
        "type": "food",
        "battle_effect": "stamina"
    },

    # Companions
    "hunting_hound": {
        "name": "Hunting Hound",
        "price": {"gold": 0, "silver": 50, "copper": 0},
        "description": "A loyal dog for hunting and companionship.",
        "type": "companion",
        "battle_effect": "companion_attack"
    },
    "warhorse": {
        "name": "Warhorse",
        "price": {"gold": 1, "silver": 0, "copper": 0},
        "description": "A sturdy steed for battle.",
        "type": "mount",
        "battle_effect": "mobility_boost"
    },

    # Magic Items
    "enchanted_ring": {
        "name": "Enchanted Ring",
        "price": {"gold": 5, "silver": 0, "copper": 0},
        "description": "A magical ring with unknown powers.",
        "type": "magic",
        "battle_effect": "luck_boost"
    },

    # Tools
    "lantern": {
        "name": "Lantern",
        "price": {"gold": 0, "silver": 8, "copper": 0},
        "description": "An oil lantern for illumination.",
        "type": "tool"
    },
    "rope": {
        "name": "Rope",
        "price": {"gold": 0, "silver": 2, "copper": 0},
        "description": "50 feet of strong hemp rope.",
        "type": "tool"
    }
}

# ========== BATTLE SYSTEM CLASSES ==========
class BattleAction(Enum):
    THRUST = "thrust"
    SLASH = "slash"
    BLOCK = "block"
    DODGE = "dodge"
    HEAL = "heal"
    FLEE = "flee"

class Battle:
    def __init__(self, challenger, opponent, ctx):
        self.challenger = challenger
        self.opponent = opponent
        self.ctx = ctx
        self.challenger_hp = 100
        self.opponent_hp = 100
        self.challenger_defense = 0
        self.opponent_defense = 0
        self.challenger_dodge = False
        self.opponent_dodge = False
        self.turn = 0  # 0 = challenger, 1 = opponent
        self.battle_log = []
        self.message = None
        self.view = None

        # Apply item effects
        self.apply_item_effects()

    def apply_item_effects(self):
        """Apply effects from equipped items"""
        # Check for armor
        for user, is_challenger in [(self.challenger, True), (self.opponent, False)]:
            inventory = get_inventory(user.id)

            if "leather_armor" in inventory:
                if is_challenger:
                    self.challenger_defense += 3
                else:
                    self.opponent_defense += 3

            if "chainmail" in inventory:
                if is_challenger:
                    self.challenger_defense += 6
                else:
                    self.opponent_defense += 6

            if "plate_armor" in inventory:
                if is_challenger:
                    self.challenger_defense += 8
                else:
                    self.opponent_defense += 8

    def add_log(self, message):
        """Add message to battle log"""
        self.battle_log.append(message)
        if len(self.battle_log) > 10:
            self.battle_log.pop(0)

    def get_status(self):
        """Get current battle status as string"""
        return (
            f"**{self.challenger.display_name}**: ❤️ {self.challenger_hp}/100 | 🛡️ {self.challenger_defense}\n"
            f"**{self.opponent.display_name}**: ❤️ {self.opponent_hp}/100 | 🛡️ {self.opponent_defense}"
        )

    def process_action(self, action, user_id):
        """Process a battle action"""
        is_challenger = (user_id == self.challenger.id)
        current_player = self.challenger if is_challenger else self.opponent

        if action == BattleAction.HEAL:
            # Check if player has healing potion
            if not has_item(user_id, "healing_potion", 1):
                return False, "You don't have a healing potion!"

            # Use healing potion
            remove_from_inventory(user_id, "healing_potion", 1)
            heal_amount = random.randint(20, 40)

            if is_challenger:
                self.challenger_hp = min(100, self.challenger_hp + heal_amount)
            else:
                self.opponent_hp = min(100, self.opponent_hp + heal_amount)

            self.add_log(f"**{current_player.display_name}** used a healing potion! +{heal_amount} HP")
            return True, f"Healed for {heal_amount} HP!"

        elif action == BattleAction.FLEE:
            # 50% chance to flee successfully
            if random.random() < 0.5:
                self.add_log(f"**{current_player.display_name}** fled from battle!")
                return "fled", "You successfully fled from battle!"
            else:
                self.add_log(f"**{current_player.display_name}** failed to flee!")
                return False, "Failed to flee! The opponent blocks your escape."

        elif action == BattleAction.BLOCK:
            defense_boost = random.randint(3, 7)
            if is_challenger:
                self.challenger_defense += defense_boost
            else:
                self.opponent_defense += defense_boost

            self.add_log(f"**{current_player.display_name}** blocked! +{defense_boost} defense")
            return True, f"Blocked successfully! +{defense_boost} defense"

        elif action == BattleAction.DODGE:
            if is_challenger:
                self.challenger_dodge = True
            else:
                self.opponent_dodge = True

            self.add_log(f"**{current_player.display_name}** is preparing to dodge!")
            return True, "Prepared to dodge next attack!"

        elif action in [BattleAction.THRUST, BattleAction.SLASH]:
            # Check if target is dodging
            target_dodging = self.opponent_dodge if is_challenger else self.challenger_dodge

            if target_dodging:
                # Reset dodge
                if is_challenger:
                    self.opponent_dodge = False
                else:
                    self.challenger_dodge = False

                self.add_log(f"**{current_player.display_name}** attacked, but the opponent dodged!")
                return True, "Attack dodged!"

            # Calculate hit chance and damage
            if action == BattleAction.THRUST:
                hit_chance = 0.7  # 70%
                min_damage = 15
                max_damage = 25
                action_name = "thrust"
            else:  # SLASH
                hit_chance = 0.8  # 80%
                min_damage = 10
                max_damage = 20
                action_name = "slash"

            # Check if hit lands
            if random.random() > hit_chance:
                self.add_log(f"**{current_player.display_name}** missed with a {action_name}!")
                return True, f"Missed with {action_name}!"

            # Calculate damage
            base_damage = random.randint(min_damage, max_damage)
            target_defense = self.opponent_defense if is_challenger else self.challenger_defense
            actual_damage = max(1, base_damage - target_defense)

            # Apply damage
            if is_challenger:
                self.opponent_hp -= actual_damage
            else:
                self.challenger_hp -= actual_damage

            self.add_log(f"**{current_player.display_name}** {action_name}ed for {actual_damage} damage!")
            return True, f"Hit for {actual_damage} damage!"

        return False, "Invalid action"

class BattleView(discord.ui.View):
    def __init__(self, battle, user_id):
        super().__init__(timeout=60)
        self.battle = battle
        self.user_id = user_id

    @discord.ui.button(label="Thrust", emoji="⚔️", style=discord.ButtonStyle.primary)
    async def thrust_button(self, interaction: discord.Interaction, button: discord.ui.Button):
        if interaction.user.id != self.user_id:
            await interaction.response.send_message("It's not your turn!", ephemeral=True)
            return

        success, message = self.battle.process_action(BattleAction.THRUST, self.user_id)
        await self.handle_action_result(interaction, success, message)

    @discord.ui.button(label="Slash", emoji="🗡️", style=discord.ButtonStyle.primary)
    async def slash_button(self, interaction: discord.Interaction, button: discord.ui.Button):
        if interaction.user.id != self.user_id:
            await interaction.response.send_message("It's not your turn!", ephemeral=True)
            return

        success, message = self.battle.process_action(BattleAction.SLASH, self.user_id)
        await self.handle_action_result(interaction, success, message)

    @discord.ui.button(label="Block", emoji="🛡️", style=discord.ButtonStyle.secondary)
    async def block_button(self, interaction: discord.Interaction, button: discord.ui.Button):
        if interaction.user.id != self.user_id:
            await interaction.response.send_message("It's not your turn!", ephemeral=True)
            return

        success, message = self.battle.process_action(BattleAction.BLOCK, self.user_id)
        await self.handle_action_result(interaction, success, message)

    @discord.ui.button(label="Dodge", emoji="🌀", style=discord.ButtonStyle.secondary)
    async def dodge_button(self, interaction: discord.Interaction, button: discord.ui.Button):
        if interaction.user.id != self.user_id:
            await interaction.response.send_message("It's not your turn!", ephemeral=True)
            return

        success, message = self.battle.process_action(BattleAction.DODGE, self.user_id)
        await self.handle_action_result(interaction, success, message)

    @discord.ui.button(label="Heal", emoji="❤️", style=discord.ButtonStyle.success)
    async def heal_button(self, interaction: discord.Interaction, button: discord.ui.Button):
        if interaction.user.id != self.user_id:
            await interaction.response.send_message("It's not your turn!", ephemeral=True)
            return

        success, message = self.battle.process_action(BattleAction.HEAL, self.user_id)
        await self.handle_action_result(interaction, success, message)

    @discord.ui.button(label="Flee", emoji="🏃", style=discord.ButtonStyle.danger)
    async def flee_button(self, interaction: discord.Interaction, button: discord.ui.Button):
        if interaction.user.id != self.user_id:
            await interaction.response.send_message("It's not your turn!", ephemeral=True)
            return

        success, message = self.battle.process_action(BattleAction.FLEE, self.user_id)
        await self.handle_action_result(interaction, success, message)

    async def handle_action_result(self, interaction, success, message):
        if success == "fled":
            # Handle flee success
            await self.end_battle(interaction, fled=True)
            return

        if not success:
            await interaction.response.send_message(message, ephemeral=True)
            return

        # Check if battle is over
        if self.battle.challenger_hp <= 0 or self.battle.opponent_hp <= 0:
            await self.end_battle(interaction)
            return

        # Switch turns
        self.battle.turn = 1 - self.battle.turn

        # Update the view for next player
        next_player_id = self.battle.challenger.id if self.battle.turn == 0 else self.battle.opponent.id
        new_view = BattleView(self.battle, next_player_id)

        # Create updated embed
        embed = discord.Embed(
            title="⚔️ Royal Duel ⚔️",
            description=f"**{self.battle.challenger.display_name if self.battle.turn == 0 else self.battle.opponent.display_name}**'s turn!\n\n{self.battle.get_status()}\n\n**Recent Actions:**\n" + "\n".join(self.battle.battle_log[-3:]),
            color=discord.Color.purple()
        )
        embed.set_footer(text="Choose your action! • Turn expires in 60 seconds")

        await interaction.response.edit_message(embed=embed, view=new_view)

    async def end_battle(self, interaction, fled=False):
        # Determine winner and loser
        if fled:
            # Player who didn't flee is winner
            winner = self.battle.opponent if self.user_id == self.battle.challenger.id else self.battle.challenger
            loser = self.battle.challenger if self.user_id == self.battle.challenger.id else self.battle.opponent
            result_type = "fled"
        else:
            # Determine by HP
            if self.battle.challenger_hp <= 0:
                winner = self.battle.opponent
                loser = self.battle.challenger
            else:
                winner = self.battle.challenger
                loser = self.battle.opponent
            result_type = "defeated"

        # Calculate winnings (10% of loser's copper for flee, 20% for defeat)
        loser_balance = get_user_balance(loser.id)
        winnings_copper = int(loser_balance["copper"] * (0.1 if fled else 0.2))

        if winnings_copper > 0:
            # Transfer coins
            remove_coins(loser.id, copper=winnings_copper)
            add_coins(winner.id, copper=winnings_copper)

        # Update battle stats
        if not fled:
            winner_damage = 100 - self.battle.opponent_hp if winner == self.battle.challenger else 100 - self.battle.challenger_hp
            loser_damage = 100 - winner_damage

            update_battle_stats(winner.id, won=True, damage=winner_damage)
            update_battle_stats(loser.id, lost=True, damage=loser_damage)
        else:
            update_battle_stats(winner.id, won=True, damage=0)
            update_battle_stats(loser.id, lost=True, damage=0)

        # Create result embed
        if fled:
            title = "🏃 Battle Ended - Flee!"
            description = f"**{loser.display_name}** fled from battle!\n**{winner.display_name}** claims victory!"
        else:
            title = "🏆 Battle Ended - Victory!"
            description = f"**{winner.display_name}** defeated **{loser.display_name}**!"

        embed = discord.Embed(
            title=title,
            description=description,
            color=discord.Color.gold() if fled else discord.Color.green()
        )

        embed.add_field(name="🏆 Victor", value=winner.display_name, inline=True)
        embed.add_field(name="💰 Winnings", value=f"{winnings_copper} copper", inline=True)

        if self.battle.battle_log:
            embed.add_field(
                name="📜 Battle Log",
                value="\n".join(self.battle.battle_log[-5:]),
                inline=False
            )

        embed.set_footer(text=f"{winner.display_name} may challenge again in 1 hour")

        await interaction.response.edit_message(embed=embed, view=None)

    async def on_timeout(self):
        # Handle timeout - battle expires
        if self.battle.message:
            embed = discord.Embed(
                title="⚔️ Battle Expired",
                description="The battle timed out due to inactivity.",
                color=discord.Color.red()
            )
            try:
                await self.battle.message.edit(embed=embed, view=None)
            except:
                pass

# ========== HELPER FUNCTIONS ==========
def create_medieval_embed(title, description, color="gold"):
    """Create a medieval-themed embed"""
    colors = {
        "gold": discord.Color.gold(),
        "green": discord.Color.green(),
        "red": discord.Color.red(),
        "blue": discord.Color.blue(),
        "purple": discord.Color.purple(),
        "orange": discord.Color.orange(),
        "battle": discord.Color.dark_purple()
    }

    embed = discord.Embed(
        title=title,
        description=description,
        color=colors.get(color, discord.Color.gold())
    )

    # Add random medieval prefix
    prefixes = [
        "Hark! ", "Verily, ", "By mine honour, ", "Prithee, ",
        "Forsooth! ", "Lo and behold! ", "Hear ye! ", "Marry! "
    ]

    if random.random() > 0.5:
        prefix = random.choice(prefixes)
        embed.description = prefix + embed.description

    return embed

def format_coins(gold, silver, copper):
    """Format coins into a readable string"""
    parts = []
    if gold > 0:
        parts.append(f"{gold} gold")
    if silver > 0:
        parts.append(f"{silver} silver")
    if copper > 0:
        parts.append(f"{copper} copper")

    if not parts:
        return "0 copper"

    return ", ".join(parts)

# ========== BACKGROUND TASKS ==========
@tasks.loop(hours=24)
async def daily_debt_interest():
    """Apply daily interest to debts"""
    print("🔄 Applying daily debt interest...")

    with sqlite3.connect(DB_NAME) as db:
        # Get all users with debt
        rows = db.execute(
            "SELECT user_id, debt FROM economy WHERE debt > 0"
        ).fetchall()

        for user_id, debt in rows:
            new_debt = int(debt * (1 + DEBT_INTEREST_RATE))
            db.execute(
                "UPDATE economy SET debt = ? WHERE user_id = ?",
                (new_debt, user_id)
            )

        db.commit()

    print(f"✅ Applied interest to {len(rows)} users")

@daily_debt_interest.before_loop
async def before_daily_task():
    await bot.wait_until_ready()
    print("✅ Daily debt interest task ready")

# ========== ECONOMY COMMANDS ==========
@bot.command(name="help")
@commands.guild_only()
async def help_command(ctx):
    """Show all available commands"""
    embed = create_medieval_embed(
        "💰 Royal Marketplace & Battle System",
        "**All available commands:**\n",
        "gold"
    )

    # Economy Commands
    embed.add_field(
        name="💰 ECONOMY COMMANDS",
        value=(
            f"`{PREFIX}labour` - Work for coins (1h cooldown)\n"
            f"`{PREFIX}daily` - Daily coins (24h cooldown)\n"
            f"`{PREFIX}market` - Browse marketplace\n"
            f"`{PREFIX}buy <item>` - Purchase an item\n"
            f"`{PREFIX}pouch [@user]` - Check coin balance\n"
            f"`{PREFIX}sack [@user]` - Check inventory\n"
            f"`{PREFIX}pay @user <amount>` - Send coins\n"
            f"`{PREFIX}gamble <amount>` - Dice game\n"
            f"`{PREFIX}slots` - Play slots (5 copper)\n"
            f"`{PREFIX}coinflip <heads/tails> <amount>` - Coin flip\n"
            f"`{PREFIX}paydebt <amount/all>` - Pay off debt"
        ),
        inline=False
    )

    # Battle Commands
    embed.add_field(
        name="⚔️ BATTLE COMMANDS",
        value=(
            f"`{PREFIX}setbroles @role1 @role2...` - Set battle roles (Admin)\n"
            f"`{PREFIX}challenge @user` - Challenge to duel\n"
            f"`{PREFIX}battlestats [@user]` - Check battle statistics\n"
            f"`{PREFIX}battlehierarchy` - View battle hierarchy\n"
            f"`{PREFIX}battlehelp` - Battle system help"
        ),
        inline=False
    )

    # Admin Commands
    embed.add_field(
        name="👑 ADMIN COMMANDS",
        value=(
            f"`{PREFIX}setmarket #channel` - Set market channel\n"
            f"`{PREFIX}setbroles` - Configure battle roles"
        ),
        inline=False
    )

    embed.set_footer(text=f"Use {PREFIX} before each command • Bot prefix: {PREFIX}")
    await ctx.send(embed=embed)

@bot.command(name="labour", aliases=["work", "toil"])
@commands.guild_only()
async def labour(ctx):
    """Work for coins"""
    # Check cooldown
    cooldown = check_cooldown(ctx.author.id, "labour", timedelta(hours=1))
    if cooldown:
        minutes = int(cooldown.total_seconds() // 60)
        seconds = int(cooldown.total_seconds() % 60)
        await ctx.send(embed=create_medieval_embed(
            "⏳ Cooldown Active",
            f"Thou must rest! Return in {minutes}m {seconds}s.",
            "red"
        ))
        return

    # Determine job and earnings
    jobs = [
        {"name": "Mining", "copper": (20, 70), "silver": (0, 5), "gold": (0, 1)},
        {"name": "Farming", "copper": (15, 50), "silver": (0, 3), "gold": (0, 0)},
        {"name": "Blacksmith", "copper": (25, 65), "silver": (0, 6), "gold": (0, 1)},
        {"name": "Merchant", "copper": (30, 85), "silver": (0, 8), "gold": (0, 2)},
        {"name": "Guard", "copper": (22, 60), "silver": (0, 5), "gold": (0, 1)}
    ]

    job = random.choice(jobs)
    copper = random.randint(job["copper"][0], job["copper"][1])
    silver = random.randint(job["silver"][0], job["silver"][1])
    gold = random.randint(job["gold"][0], job["gold"][1])

    # Add coins
    add_coins(ctx.author.id, gold, silver, copper)
    set_cooldown(ctx.author.id, "labour")

    # Send response
    earnings = format_coins(gold, silver, copper)
    embed = create_medieval_embed(
        "🔨 Honest Labour",
        f"**{job['name']}**\n\nThou hast earned: {earnings}",
        "green"
    )
    await ctx.send(embed=embed)

@bot.command(name="daily")
@commands.guild_only()
async def daily(ctx):
    """Claim daily coins"""
    cooldown = check_cooldown(ctx.author.id, "daily", timedelta(hours=24))
    if cooldown:
        hours = int(cooldown.total_seconds() // 3600)
        minutes = int((cooldown.total_seconds() % 3600) // 60)
        await ctx.send(embed=create_medieval_embed(
            "⏳ Cooldown Active",
            f"Thy daily stipend refreshes in {hours}h {minutes}m.",
            "red"
        ))
        return

    # Daily reward
    base_copper = 150
    bonus = random.randint(0, 75)
    total_copper = base_copper + bonus

    add_coins(ctx.author.id, copper=total_copper)
    set_cooldown(ctx.author.id, "daily")

    embed = create_medieval_embed(
        "🏦 Daily Stipend",
        f"The Crown grants thee **{total_copper}** copper!\n*(Base: {base_copper} + Bonus: {bonus})*",
        "green"
    )
    await ctx.send(embed=embed)

@bot.command(name="market", aliases=["shop", "store"])
@commands.guild_only()
async def market(ctx):
    """Browse the marketplace"""
    embed = create_medieval_embed(
        "🏪 Royal Marketplace",
        "**Fine wares from across the realm!**\n*Use `!buy <item_name>` to purchase*\n",
        "gold"
    )

    # Categorize items
    categories = {
        "⚔️ Weapons": [k for k, v in MARKET_ITEMS.items() if v["type"] == "weapon"],
        "🛡️ Armor": [k for k, v in MARKET_ITEMS.items() if v["type"] == "armor"],
        "🧪 Potions": [k for k, v in MARKET_ITEMS.items() if v["type"] == "potion"],
        "🍞 Provisions": [k for k, v in MARKET_ITEMS.items() if v["type"] in ["food", "drink"]],
        "🐕 Companions": [k for k, v in MARKET_ITEMS.items() if v["type"] in ["companion", "mount"]],
        "🔮 Magic": [k for k, v in MARKET_ITEMS.items() if v["type"] == "magic"],
        "🛠️ Tools": [k for k, v in MARKET_ITEMS.items() if v["type"] == "tool"]
    }

    for category, items in categories.items():
        if items:
            items_text = []
            for item_key in items[:5]:  # Show first 5 items per category
                item = MARKET_ITEMS[item_key]
                price = format_coins(
                    item["price"]["gold"],
                    item["price"]["silver"],
                    item["price"]["copper"]
                )
                items_text.append(f"• **{item['name']}** - {price}")

            if items_text:
                embed.add_field(
                    name=category,
                    value="\n".join(items_text),
                    inline=False
                )

    embed.set_footer(text=f"Total items: {len(MARKET_ITEMS)} • Use {PREFIX}buy <item_name>")
    await ctx.send(embed=embed)

@bot.command(name="buy")
@commands.guild_only()
async def buy(ctx, *, item_name: str):
    """Buy an item from the market"""
    item_key = item_name.lower().replace(" ", "_")

    if item_key not in MARKET_ITEMS:
        # Try to find similar items
        similar = [k for k in MARKET_ITEMS.keys() if item_name.lower() in k.replace("_", " ")]
        if similar:
            suggestion = MARKET_ITEMS[similar[0]]["name"]
            await ctx.send(embed=create_medieval_embed(
                "❌ Item Not Found",
                f"Didst thou mean **{suggestion}**?\nUse `{PREFIX}market` to see all wares.",
                "red"
            ))
        else:
            await ctx.send(embed=create_medieval_embed(
                "❌ Item Not Found",
                f"No such ware as '{item_name}'.\nUse `{PREFIX}market` to see all wares.",
                "red"
            ))
        return

    item = MARKET_ITEMS[item_key]
    price = item["price"]

    # Check if user has enough coins
    balance = get_user_balance(ctx.author.id)
    total_user_copper = (
        balance["gold"] * 10000 +
        balance["silver"] * 100 +
        balance["copper"]
    )

    total_price_copper = (
        price["gold"] * 10000 +
        price["silver"] * 100 +
        price["copper"]
    )

    if total_user_copper < total_price_copper:
        await ctx.send(embed=create_medieval_embed(
            "❌ Insufficient Funds",
            f"Thou needest {format_coins(**price)} for {item['name']}.\nThou hast {format_coins(**balance)}.",
            "red"
        ))
        return

    # Purchase item
    remove_coins(
        ctx.author.id,
        price["gold"],
        price["silver"],
        price["copper"]
    )

    add_to_inventory(ctx.author.id, item_key)

    embed = create_medieval_embed(
        "✅ Purchase Complete!",
        f"Thou hast purchased **{item['name']}** for {format_coins(**price)}!\n\n*{item['description']}*",
        "green"
    )

    if "battle_effect" in item:
        embed.add_field(
            name="⚔️ Battle Effect",
            value=item["battle_effect"].replace("_", " ").title(),
            inline=False
        )

    await ctx.send(embed=embed)

@bot.command(name="pouch", aliases=["balance", "coins", "purse"])
@commands.guild_only()
async def pouch(ctx, member: discord.Member = None):
    """Check coin balance"""
    target = member or ctx.author
    balance = get_user_balance(target.id)

    embed = create_medieval_embed(
        f"💰 {target.display_name}'s Purse",
        f"**Gold:** {balance['gold']}\n**Silver:** {balance['silver']}\n**Copper:** {balance['copper']}\n\n**Total Value:** {format_coins(**balance)}",
        "gold"
    )

    if balance["debt"] > 0:
        embed.add_field(
            name="⚖️ Debt to the Crown",
            value=f"{balance['debt']} copper\n*Interest: {DEBT_INTEREST_RATE*100}% daily*",
            inline=False
        )

    await ctx.send(embed=embed)

@bot.command(name="sack", aliases=["inventory", "inv", "bag"])
@commands.guild_only()
async def sack(ctx, member: discord.Member = None):
    """Check inventory"""
    target = member or ctx.author
    inventory = get_inventory(target.id)

    if not inventory:
        embed = create_medieval_embed(
            f"🎒 {target.display_name}'s Inventory",
            "Thy sack is empty as a beggar's bowl!\nVisit the market with `!market`",
            "blue"
        )
    else:
        # Categorize items
        categories = {}
        for item_key, quantity in inventory.items():
            if item_key in MARKET_ITEMS:
                item_type = MARKET_ITEMS[item_key]["type"]
                if item_type not in categories:
                    categories[item_type] = []
                categories[item_type].append(f"• {MARKET_ITEMS[item_key]['name']} (x{quantity})")

        description = f"**Total Items:** {sum(inventory.values())}\n**Unique Items:** {len(inventory)}\n\n"

        for category, items in categories.items():
            description += f"**{category.title()}:**\n" + "\n".join(items[:10]) + "\n\n"
            if len(items) > 10:
                description += f"... and {len(items) - 10} more\n\n"

        embed = create_medieval_embed(
            f"🎒 {target.display_name}'s Inventory",
            description,
            "blue"
        )

    await ctx.send(embed=embed)

@bot.command(name="pay")
@commands.guild_only()
async def pay(ctx, member: discord.Member, amount: int):
    """Pay coins to another user"""
    if member.bot:
        await ctx.send(embed=create_medieval_embed(
            "❌ Invalid Target",
            "Thou cannot pay automatons!",
            "red"
        ))
        return

    if member.id == ctx.author.id:
        await ctx.send(embed=create_medieval_embed(
            "❌ Invalid Target",
            "Thou cannot pay thyself!",
            "red"
        ))
        return

    if amount <= 0:
        await ctx.send(embed=create_medieval_embed(
            "❌ Invalid Amount",
            "Amount must be positive!",
            "red"
        ))
        return

    success, message = transfer_coins(ctx.author.id, member.id, amount)

    if success:
        embed = create_medieval_embed(
            "✅ Payment Sent",
            f"Thou hast paid **{amount}** copper to {member.display_name}!",
            "green"
        )
    else:
        embed = create_medieval_embed(
            "❌ Payment Failed",
            message,
            "red"
        )

    await ctx.send(embed=embed)

@bot.command(name="gamble")
@commands.guild_only()
async def gamble(ctx, amount: int = 10):
    """Gamble with dice"""
    if amount <= 0:
        await ctx.send(embed=create_medieval_embed(
            "❌ Invalid Bet",
            "Bet must be positive!",
            "red"
        ))
        return

    balance = get_user_balance(ctx.author.id)
    if balance["copper"] < amount:
        await ctx.send(embed=create_medieval_embed(
            "❌ Insufficient Funds",
            f"Thou needest {amount} copper but hast only {balance['copper']}!",
            "red"
        ))
        return

    # Roll dice
    player_roll = random.randint(1, 12)
    house_roll = random.randint(1, 12)

    if player_roll > house_roll:
        # Win
        add_coins(ctx.author.id, copper=amount)
        result = f"**Victory!** Thou gainest {amount} copper!"
        color = "green"
    elif player_roll < house_roll:
        # Lose
        remove_coins(ctx.author.id, copper=amount)
        result = f"**Defeat!** Thou losest {amount} copper."
        color = "red"
    else:
        # Tie
        result = "**Standoff!** Thy coin is returned."
        color = "gold"

    embed = create_medieval_embed(
        "🎲 Dice Game",
        f"Thy roll: **{player_roll}**\nHouse roll: **{house_roll}**\n\n{result}",
        color
    )
    await ctx.send(embed=embed)

@bot.command(name="slots")
@commands.guild_only()
async def slots(ctx):
    """Play the slot machine"""
    cost = 5
    balance = get_user_balance(ctx.author.id)

    if balance["copper"] < cost:
        await ctx.send(embed=create_medieval_embed(
            "❌ Insufficient Funds",
            f"Thou needest {cost} copper to play!",
            "red"
        ))
        return

    remove_coins(ctx.author.id, copper=cost)

    # Generate slots
    symbols = ["🍒", "⭐", "🔔", "👑", "💎", "⚔️", "🛡️"]
    slots_result = [random.choice(symbols) for _ in range(3)]

    # Check win
    if slots_result[0] == slots_result[1] == slots_result[2]:
        # Jackpot - all three match
        if slots_result[0] == "💎":
            win = 200
            message = "**DIAMOND JACKPOT!** 💎"
        else:
            win = 40
            message = "**THREE OF A KIND!**"
    elif slots_result[0] == slots_result[1] or slots_result[1] == slots_result[2]:
        # Pair
        win = 10
        message = "**PAIR WIN!**"
    else:
        # No win
        win = 0
        message = "**NO WIN**"

    if win > 0:
        add_coins(ctx.author.id, copper=win)
        result = f"Thou hast won **{win}** copper!"
        color = "green"
        net = win - cost
        if net > 0:
            result += f" (Net: +{net})"
    else:
        result = f"Thou hast lost **{cost}** copper."
        color = "red"

    embed = create_medieval_embed(
        "🎰 Royal Slots",
        f"[ {slots_result[0]} | {slots_result[1]} | {slots_result[2]} ]\n\n{message}\n{result}",
        color
    )
    await ctx.send(embed=embed)

@bot.command(name="coinflip")
@commands.guild_only()
async def coinflip(ctx, choice: str, amount: int = 10):
    """Flip a coin for bets"""
    if choice.lower() not in ["heads", "tails", "h", "t"]:
        await ctx.send(embed=create_medieval_embed(
            "❌ Invalid Choice",
            "Usage: `!coinflip <heads/tails> <amount>`",
            "red"
        ))
        return

    if amount <= 0:
        await ctx.send(embed=create_medieval_embed(
            "❌ Invalid Bet",
            "Bet must be positive!",
            "red"
        ))
        return

    balance = get_user_balance(ctx.author.id)
    if balance["copper"] < amount:
        await ctx.send(embed=create_medieval_embed(
            "❌ Insufficient Funds",
            f"Thou needest {amount} copper but hast only {balance['copper']}!",
            "red"
        ))
        return

    # Flip coin
    result = random.choice(["heads", "tails"])
    player_choice = "heads" if choice.lower() in ["heads", "h"] else "tails"

    if player_choice == result:
        # Win
        add_coins(ctx.author.id, copper=amount)
        outcome = "**VICTORY!** 🏆"
        win_lose = f"Thou gainest **{amount}** copper!"
        color = "green"
    else:
        # Lose
        remove_coins(ctx.author.id, copper=amount)
        outcome = "**DEFEAT!** 💀"
        win_lose = f"Thou losest **{amount}** copper."
        color = "red"

    embed = create_medieval_embed(
        f"🪙 {outcome}",
        f"Thy choice: **{player_choice}**\nCoin landed: **{result}**\n\n{win_lose}",
        color
    )
    await ctx.send(embed=embed)

@bot.command(name="paydebt")
@commands.guild_only()
async def paydebt(ctx, amount: str = "all"):
    """Pay off debt"""
    balance = get_user_balance(ctx.author.id)

    if balance["debt"] <= 0:
        await ctx.send(embed=create_medieval_embed(
            "✅ No Debt",
            "Thou hast no debt to the Crown!",
            "green"
        ))
        return

    try:
        if amount.lower() == "all":
            pay_amount = min(balance["debt"], balance["copper"])
        else:
            pay_amount = int(amount)

        if pay_amount <= 0:
            await ctx.send(embed=create_medieval_embed(
                "❌ Invalid Amount",
                "Amount must be positive!",
                "red"
            ))
            return

        if pay_amount > balance["copper"]:
            await ctx.send(embed=create_medieval_embed(
                "❌ Insufficient Funds",
                f"Thou needest {pay_amount} copper but hast only {balance['copper']}!",
                "red"
            ))
            return

        pay_amount = min(pay_amount, balance["debt"])

        # Pay debt
        remove_coins(ctx.author.id, copper=pay_amount)
        new_balance = update_user_balance(ctx.author.id)

        if new_balance["debt"] <= 0:
            message = "**Debt fully settled!** Thou art free of obligation!"
            extra = "The royal scribe stamps thy ledger CLEAR."
        else:
            message = f"Thou hast paid **{pay_amount}** copper toward thy debt!"
            extra = f"Remaining debt: **{new_balance['debt']}** copper"

        embed = create_medieval_embed(
            "💰 Debt Payment",
            f"{message}\n\n{extra}",
            "green"
        )

        await ctx.send(embed=embed)

    except ValueError:
        await ctx.send(embed=create_medieval_embed(
            "❌ Invalid Amount",
            "Use a number or 'all' to pay thy debt.",
            "red"
        ))

# ========== BATTLE COMMANDS ==========
@bot.command(name="setbroles")
@commands.has_permissions(administrator=True)
@commands.guild_only()
async def setbroles(ctx, *roles: discord.Role):
    """Set which roles can participate in battles"""
    if not roles:
        await ctx.send(embed=create_medieval_embed(
            "❌ Missing Roles",
            f"Usage: `{PREFIX}setbroles @King @Queen @Duke @Marquise @Count @Viscount @Baron`",
            "red"
        ))
        return

    role_ids = [role.id for role in roles]
    set_battle_roles(ctx.guild.id, role_ids)

    # Sort by hierarchy (position)
    sorted_roles = sorted(roles, key=lambda r: r.position, reverse=True)
    role_list = "\n".join([f"• **{role.name}**" for role in sorted_roles])

    embed = create_medieval_embed(
        "⚔️ Battle Roles Configured",
        f"The following noble ranks may now engage in royal duels:\n\n{role_list}",
        "battle"
    )

    embed.set_footer(text=f"Hierarchy: {sorted_roles[0].name} (highest) to {sorted_roles[-1].name} (lowest)")
    await ctx.send(embed=embed)

@bot.command(name="challenge", aliases=["duel", "fight"])
@commands.guild_only()
async def challenge(ctx, opponent: discord.Member):
    """Challenge another noble to a duel"""
    # Check if challenger can battle
    if not can_user_battle(ctx.author, ctx.guild):
        await ctx.send(embed=create_medieval_embed(
            "❌ Not Authorized",
            "Thou art not of noble rank to issue challenges!\nAsk an administrator to set battle roles with `!setbroles`",
            "red"
        ))
        return

    # Check if opponent can battle
    if not can_user_battle(opponent, ctx.guild):
        await ctx.send(embed=create_medieval_embed(
            "❌ Invalid Opponent",
            f"{opponent.display_name} is not of noble rank to accept challenges!",
            "red"
        ))
        return

    # Check cooldown
    cooldown = check_cooldown(ctx.author.id, "battle", timedelta(hours=1))
    if cooldown:
        minutes = int(cooldown.total_seconds() // 60)
        seconds = int(cooldown.total_seconds() % 60)
        await ctx.send(embed=create_medieval_embed(
            "⏳ Cooldown Active",
            f"Thou must rest from thy last duel! Return in **{minutes}** minutes and **{seconds}** seconds.",
            "red"
        ))
        return

    # Basic checks
    if opponent.id == ctx.author.id:
        await ctx.send(embed=create_medieval_embed(
            "❌ Invalid Challenge",
            "Thou cannot challenge thyself! That would be madness!",
            "red"
        ))
        return

    if opponent.bot:
        await ctx.send(embed=create_medieval_embed(
            "❌ Invalid Challenge",
            "Thou cannot challenge automatons or spirits!",
            "red"
        ))
        return

    # Get hierarchy info
    hierarchy = get_battle_hierarchy(ctx.guild)
    challenger_rank = next(
        (role for role in ctx.author.roles if role.id in get_battle_roles(ctx.guild.id)),
        None
    )
    opponent_rank = next(
        (role for role in opponent.roles if role.id in get_battle_roles(ctx.guild.id)),
        None
    )

    # Create challenge embed
    embed = create_medieval_embed(
        "⚔️ Royal Challenge Issued! ⚔️",
        f"**{ctx.author.display_name}** ({challenger_rank.name if challenger_rank else 'Noble'}) "
        f"challenges **{opponent.display_name}** ({opponent_rank.name if opponent_rank else 'Noble'}) to a duel!\n\n"
        "The challenged must accept within 60 seconds to proceed.",
        "battle"
    )

    if hierarchy:
        embed.add_field(
            name="🏰 Battle Hierarchy",
            value="\n".join([f"• {role.name}" for role in hierarchy]),
            inline=False
        )

    # Show item advantages
    challenger_items = get_inventory(ctx.author.id)
    opponent_items = get_inventory(opponent.id)

    challenger_battle_items = sum(
        1 for item in challenger_items
        if item in MARKET_ITEMS and MARKET_ITEMS[item]["type"] in ["weapon", "armor", "magic"]
    )

    opponent_battle_items = sum(
        1 for item in opponent_items
        if item in MARKET_ITEMS and MARKET_ITEMS[item]["type"] in ["weapon", "armor", "magic"]
    )

    embed.add_field(
        name="🗡️ Challenger's Arsenal",
        value=f"{challenger_battle_items} battle items",
        inline=True
    )

    embed.add_field(
        name="🛡️ Opponent's Arsenal",
        value=f"{opponent_battle_items} battle items",
        inline=True
    )

    embed.set_footer(text=f"{opponent.display_name}, react with ✅ to accept or ❌ to decline")

    # Send challenge
    challenge_msg = await ctx.send(embed=embed)

    # Add reactions
    await challenge_msg.add_reaction("✅")
    await challenge_msg.add_reaction("❌")

    # Wait for response
    def check(reaction, user):
        return (
            user == opponent and
            str(reaction.emoji) in ["✅", "❌"] and
            reaction.message.id == challenge_msg.id
        )

    try:
        reaction, user = await bot.wait_for("reaction_add", timeout=60.0, check=check)

        if str(reaction.emoji) == "❌":
            # Challenge declined
            embed = create_medieval_embed(
                "⚔️ Challenge Declined",
                f"**{opponent.display_name}** hath declined the duel!\n\n"
                f"**{ctx.author.display_name}** must wait for another challenger.",
                "red"
            )
            await challenge_msg.edit(embed=embed)
            await challenge_msg.clear_reactions()
            return

        # Challenge accepted - clear reactions
        await challenge_msg.clear_reactions()

        # Create battle
        battle = Battle(ctx.author, opponent, ctx)

        # Randomly decide who goes first (50/50 chance)
        battle.turn = random.randint(0, 1)

        # Create battle view for first player
        first_player_id = battle.challenger.id if battle.turn == 0 else battle.opponent.id
        first_player = battle.challenger if battle.turn == 0 else battle.opponent

        view = BattleView(battle, first_player_id)

        # Create battle embed
        embed = create_medieval_embed(
            "⚔️ Royal Duel Begins! ⚔️",
            f"**{first_player.display_name}** goes first!\n\n{battle.get_status()}",
            "battle"
        )

        embed.set_footer(text="Choose an action below! • Turn expires in 60 seconds")

        # Send battle message
        battle_msg = await ctx.send(embed=embed, view=view)
        battle.message = battle_msg

        # Set cooldown for challenger
        set_cooldown(ctx.author.id, "battle")

    except asyncio.TimeoutError:
        # Challenge expired
        embed = create_medieval_embed(
            "⚔️ Challenge Expired",
            f"**{opponent.display_name}** did not respond in time.\n\n"
            f"The challenge from **{ctx.author.display_name}** hath expired.",
            "orange"
        )
        await challenge_msg.edit(embed=embed)
        await challenge_msg.clear_reactions()

@bot.command(name="battlestats", aliases=["bstats", "duelstats"])
@commands.guild_only()
async def battlestats(ctx, member: discord.Member = None):
    """Check battle statistics"""
    target = member or ctx.author

    # Check if target can battle
    if not can_user_battle(target, ctx.guild):
        await ctx.send(embed=create_medieval_embed(
            "❌ Not a Warrior",
            f"{target.display_name} is not of noble rank to participate in battles!",
            "red"
        ))
        return

    stats = get_battle_stats(target.id)

    # Get battle role
    battle_role = next(
        (role for role in target.roles if role.id in get_battle_roles(ctx.guild.id)),
        None
    )

    # Determine status
    if stats["total_fights"] == 0:
        status = "🛡️ Untested"
    elif stats["win_rate"] >= 80:
        status = "🌟 Legendary Warrior"
    elif stats["win_rate"] >= 60:
        status = "⚔️ Master Duelist"
    elif stats["win_rate"] >= 40:
        status = "🛡️ Skilled Fighter"
    elif stats["win_rate"] >= 20:
        status = "🎯 Novice Combatant"
    else:
        status = "🛠️ Training Needed"

    embed = create_medieval_embed(
        f"⚔️ Battle Record of {target.display_name}",
        f"**Rank:** {battle_role.name if battle_role else 'Noble'}\n**Status:** {status}",
        "battle"
    )

    embed.add_field(name="🏆 Victories", value=f"**{stats['wins']}**", inline=True)
    embed.add_field(name="🏳️ Defeats", value=f"**{stats['losses']}**", inline=True)
    embed.add_field(name="🤝 Draws", value=f"**{stats['draws']}**", inline=True)

    embed.add_field(name="📊 Win Rate", value=f"**{stats['win_rate']}%**", inline=True)
    embed.add_field(name="⚔️ Duels Fought", value=f"**{stats['duels_fought']}**", inline=True)
    embed.add_field(name="💥 Total Damage", value=f"**{stats['total_damage']}**", inline=True)

    embed.add_field(name="⚡ Avg Damage/Duel", value=f"**{stats['avg_damage']}**", inline=True)

    # Show equipped battle items
    inventory = get_inventory(target.id)
    battle_items = {
        k: v for k, v in inventory.items()
        if k in MARKET_ITEMS and MARKET_ITEMS[k]["type"] in ["weapon", "armor", "magic", "potion"]
    }

    if battle_items:
        item_list = "\n".join([
            f"• {MARKET_ITEMS[k]['name']} (x{v})"
            for k, v in battle_items.items()
        ])
        embed.add_field(
            name="🗡️ Battle Arsenal",
            value=item_list[:500] + ("..." if len(item_list) > 500 else ""),
            inline=False
        )

    embed.set_footer(text=f"Use {PREFIX}challenge @noble to issue a duel")
    await ctx.send(embed=embed)

@bot.command(name="battlehierarchy", aliases=["bhierarchy", "ranks"])
@commands.guild_only()
async def battlehierarchy(ctx):
    """Show the battle hierarchy"""
    hierarchy = get_battle_hierarchy(ctx.guild)

    if not hierarchy:
        await ctx.send(embed=create_medieval_embed(
            "❌ No Battle Roles",
            "No battle roles have been set!\n"
            f"An administrator must use `{PREFIX}setbroles` to establish the noble ranks.",
            "red"
        ))
        return

    embed = create_medieval_embed(
        "🏰 Royal Battle Hierarchy",
        "The noble ranks from highest to lowest authority:\n",
        "battle"
    )

    for i, role in enumerate(hierarchy, 1):
        # Count members with this role who can battle
        members_with_role = [
            member for member in ctx.guild.members
            if role in member.roles and can_user_battle(member, ctx.guild)
        ]

        # Get top duelist in this rank
        top_duelist = None
        top_wins = 0

        for member in members_with_role:
            stats = get_battle_stats(member.id)
            if stats["wins"] > top_wins:
                top_wins = stats["wins"]
                top_duelist = member

        rank_info = f"**{i}. {role.name}**\n"
        rank_info += f"Members: **{len(members_with_role)}**\n"

        if top_duelist and top_wins > 0:
            rank_info += f"Champion: **{top_duelist.display_name}** ({top_wins} wins)\n"

        embed.add_field(
            name=f"🎖️ {role.name}",
            value=rank_info,
            inline=False
        )

    embed.set_footer(text="Only these noble ranks may issue and accept challenges")
    await ctx.send(embed=embed)

@bot.command(name="battlehelp")
@commands.guild_only()
async def battlehelp(ctx):
    """Display battle system help"""
    embed = create_medieval_embed(
        "⚔️ Royal Battle System",
        "**Hark!** Here be the commands for honorable duels:\n",
        "battle"
    )

    commands_list = [
        (f"{PREFIX}setbroles", "Set which noble roles can battle (Admin only)"),
        (f"{PREFIX}challenge @user", "Challenge another noble to a duel"),
        (f"{PREFIX}battlestats [@user]", "Check thine or another's battle statistics"),
        (f"{PREFIX}battlehierarchy", "View the noble battle hierarchy"),
        (f"{PREFIX}market", "Browse wares that can aid thee in battle"),
        (f"{PREFIX}buy <item>", "Purchase weapons, armor, and potions for battle")
    ]

    for cmd, desc in commands_list:
        embed.add_field(name=f"**{cmd}**", value=f"*{desc}*", inline=False)

    embed.add_field(
        name="🗡️ Battle Actions:",
        value=(
            "• **Thrust**: High damage (70% hit chance)\n"
            "• **Slash**: Medium damage (80% hit chance)\n"
            "• **Block**: Boost defense for next turn\n"
            "• **Dodge**: Avoid next attack\n"
            "• **Heal**: Use healing potion (requires item)\n"
            "• **Flee**: Attempt to escape (50% chance)"
        ),
        inline=False
    )

    embed.add_field(
        name="🏆 Battle Rules:",
        value=(
            "• Only nobles with battle roles may duel\n"
            "• 1 hour cooldown between challenges\n"
            "• Winner claims 20% of loser's copper\n"
            "• Items from market affect battle performance\n"
            "• Hierarchy determines social standing"
        ),
        inline=False
    )

    embed.set_footer(text="Prove thy worth in honorable combat!")
    await ctx.send(embed=embed)

# ========== ADMIN COMMANDS ==========
@bot.command(name="setmarket")
@commands.has_permissions(administrator=True)
@commands.guild_only()
async def setmarket(ctx, channel: discord.TextChannel):
    """Set the market announcement channel"""
    with sqlite3.connect(DB_NAME) as db:
        db.execute("""
            INSERT OR REPLACE INTO guild_config (guild_id, market_channel)
            VALUES (?, ?)
        """, (ctx.guild.id, channel.id))
        db.commit()

    await ctx.send(embed=create_medieval_embed(
        "✅ Market Channel Set",
        f"The royal market announcements shall now echo in {channel.mention}!",
        "green"
    ))

# ========== ERROR HANDLING ==========
@bot.event
async def on_command_error(ctx, error):
    """Handle command errors gracefully"""
    if isinstance(error, commands.CommandNotFound):
        return

    error_messages = {
        commands.MissingPermissions: "🚫 Thou lacketh the necessary permissions for this command!",
        commands.NoPrivateMessage: "⚠️ This command may only be used within the royal court (server)!",
        commands.MissingRequiredArgument: f"❌ Thou hast forgotten a required argument! Use `{PREFIX}help` for guidance.",
        commands.BadArgument: "❌ Invalid argument provided! Check thy command and try again.",
        commands.MemberNotFound: "❌ I could not find that soul in our realm!",
        commands.ChannelNotFound: "❌ I know not of that hall in our castle!",
        commands.RoleNotFound: "❌ That noble rank doth not exist in our kingdom!",
    }

    for error_type, message in error_messages.items():
        if isinstance(error, error_type):
            await ctx.send(embed=create_medieval_embed(
                "Command Error",
                message,
                "red"
            ))
            return

    # Generic error
    print(f"Unhandled error: {type(error).__name__}: {error}")
    await ctx.send(embed=create_medieval_embed(
        "An Error Occurred",
        "A mishap hath befallen the royal merchants! They shall be informed.",
        "red"
    ))

# ========== WEB SERVER FOR RENDER.COM ==========
async def health_check(request):
    """Health check endpoint for Render.com"""
    return web.Response(text="🤖 Royal Market Bot is alive and well!")

def run_web_server():
    """Run a simple web server for Render.com health checks"""
    app = web.Application()
    app.router.add_get('/', health_check)
    app.router.add_get('/health', health_check)

    async def start_server():
        runner = web.AppRunner(app)
        await runner.setup()
        site = web.TCPSite(runner, '0.0.0.0', PORT)
        await site.start()
        print(f"🌐 Web server running on port {PORT}")

    loop = asyncio.new_event_loop()
    asyncio.set_event_loop(loop)
    loop.run_until_complete(start_server())
    loop.run_forever()

# ========== BOT EVENTS ==========
@bot.event
async def on_ready():
    """Called when bot is ready"""
    print(f'✅ Bot logged in as {bot.user.name}')
    print(f'📊 Serving {len(bot.guilds)} guild(s)')
    print(f'💰 Economy system ready')
    print(f'⚔️  Battle system ready')
    print(f'🏪 Marketplace ready with {len(MARKET_ITEMS)} items')
    print('────────────────────────────────────')

    # Start background tasks
    if not daily_debt_interest.is_running():
        daily_debt_interest.start()
        print('✅ Daily debt interest task started')

# ========== MAIN ENTRY POINT ==========
if __name__ == "__main__":
    # Initialize database
    print("🚀 Initializing Royal Market Bot...")
    init_db()

    # Start web server in separate thread for Render.com
    print(f"🌐 Starting web server on port {PORT}...")
    web_thread = threading.Thread(target=run_web_server, daemon=True)
    web_thread.start()

    # Run the bot
    print("🤖 Starting Discord bot...")
    bot.run(TOKEN)
