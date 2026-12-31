"""Deterministic Stronghold damage estimates on a shared 20 FPS timeline."""

from collections import defaultdict, deque
from dataclasses import dataclass, field
from math import ceil, floor, prod

from .garrison_support import SupportEffect, SupportTimeline

FPS = 20
DAMAGE_LIMIT = 300_000
DUMMY_WINDOW = 150
DPS_SAMPLE_SECONDS = 5
DPS_SAMPLE_FRAMES = DPS_SAMPLE_SECONDS * FPS


@dataclass(frozen=True)
class Target:
    name: str
    health: float
    defense: float
    resistance: float
    boss: bool = True
    hidden: bool = False
    fallback: str = ""
    freeze_immune: bool = False
    portrait_id: str = ""
    window: int = DUMMY_WINDOW


@dataclass(frozen=True)
class Skill:
    mode: str = ""
    duration: float = 0
    sp_type: str = ""
    sp_cost: float = 0
    initial_sp: float = 0
    charge: int = 1
    sp_gain: float = 1
    attack: float = 0
    speed: float = 0
    interval_delta: float = 0
    scale: float = 1
    hits: int = 1
    damage_type: str | None = None
    burst: bool = False
    periodic: tuple | None = None
    ammo: int = 0
    hit_gap: float = 0
    animation: float = 0
    added_periodic: tuple | None = None
    current_health_scale: float = 0
    max_health_scale: float = 0
    health_damage_type: str = "true"
    health_floor_scale: float = 0
    estimated: bool = False
    permanent: bool = False
    stops_attacks: bool = False
    support: tuple[SupportEffect, ...] = ()
    chill_duration: float = 0
    frozen_finish_scale: float = 0
    max_casts: int = 0
    opening_arts: float = 0
    bonus_arts: float = 0
    ignore_res: float = 0
    charge_by_healing: bool = False
    decaying_speed: bool = False
    lock_attack: bool = False
    carlton_splash: float = 0


@dataclass(frozen=True)
class Damage:
    kind: str
    scale: float
    chance: float = 1


@dataclass(frozen=True)
class Summon:
    interval: float
    damage_type: str
    scale: float = 0
    attack: float = 0
    count: int = 1
    duration: float = 0
    redeploy: float = 0
    defense_reduction: float = 0


@dataclass(frozen=True)
class CarltonDance:
    token_hp: int
    scale: float
    interval: float
    duration: float
    ignore_per_stack: float
    max_stacks: int


@dataclass(frozen=True)
class BondScaling:
    bonds: tuple[str, ...]
    step: int
    attack: float = 0
    speed: float = 0
    sp_rate: float = 0
    flat_attack: float = 0
    duration: float = 0

    def stacks(self, layers: dict[str, int]) -> int:
        return sum(layers.get(key, 0) for key in self.bonds) // self.step


@dataclass
class Equipment:
    attack: float = 0
    speed: float = 0
    active_attack: float = 0
    active_speed: float = 0
    initial_sp: float = 0
    sp_per_second: float = 0
    skill_cost: float = 1
    skill_cost_floor: float = 0
    skill_speed: float = 1
    attack_per_skill: list[tuple[float, int]] = field(default_factory=list)
    speed_by_time: list[tuple[float, float, int]] = field(default_factory=list)
    speed_per_attack: list[tuple[float, int]] = field(default_factory=list)
    fading_damage: list[tuple[float, float, float, float]] = field(default_factory=list)
    extra_damage: list[Damage] = field(default_factory=list)
    attack_procs: list[tuple[float, float]] = field(default_factory=list)
    splash: list[tuple[int, float, float, float]] = field(default_factory=list)
    burn: float = 0
    weakness: bool = False
    element_multiplier: float = 1
    penetration: list[tuple[float, float, float]] = field(default_factory=list)
    distance_multiplier: float = 1
    chill: list[tuple[float, float]] = field(default_factory=list)


@dataclass(frozen=True)
class Fighter:
    slot: int
    attack: float
    interval: float
    damage_type: str
    skill: Skill = Skill()
    profession: str = ""
    attack_bonus: float = 0
    speed: float = 100
    hits: int = 1
    normal_scale: float = 1
    stacking_attack: tuple[float, float] = (0, 0)
    drone: tuple[float, float, float] | None = None
    crit: tuple[float, float] = (0, 1)
    piercing: tuple[float, float] = (0, 0)
    poison: tuple[float, float] = (0, 0)
    sp_pulse: tuple[float, float] = (0, 0)
    defense_penetration: float = 0
    resistance_penetration: float = 0
    bonds: frozenset[str] = frozenset()
    ranged: bool = False
    promoted: bool = False
    equips: tuple[str, ...] = ()
    gear: Equipment = field(default_factory=Equipment)
    summons: tuple[Summon, ...] = ()
    deploy_damage: tuple[Damage, ...] = ()
    skill_bonus_damage: tuple[Damage, ...] = ()
    layers_per_skill: tuple[tuple[str, int, int], ...] = ()
    bond_scaling: tuple[BondScaling, ...] = ()
    attack_extras: tuple[Damage, ...] = ()
    cast_strike: tuple[float, float] = (0, 0)
    execute_bonus: tuple[float, float] = (0, 0)
    after_cast_dot: tuple[float, float] = (0, 0)
    carlton_dance: CarltonDance | None = None
    ignore_res: float = 0
    ignore_def: float = 0
    sp_on_elite_hit: float = 0
    magazine: int = 0
    reload_count: int = 1
    factions: frozenset[str] = frozenset()
    support: tuple[SupportEffect, ...] = ()
    chill_duration: float = 0

    @property
    def support_effects(self) -> tuple[SupportEffect, ...]:
        return self.support + self.skill.support


@dataclass(frozen=True)
class Result:
    damage: dict[int, float]
    attacks: dict[int, int]
    elapsed_frames: int
    killed: bool
    dps_series: dict[int, tuple[float, ...]]

    @property
    def seconds(self) -> float:
        return self.elapsed_frames / FPS


def frames(seconds: float) -> int:
    return max(1, ceil(seconds * FPS - 1e-8))


def packet_damage(kind: str, amount: float, defense: float, resistance: float, multiplier: float = 1, *,
                  fragile: float = 1, arts_taken: float = 1) -> float:
    if kind in {"physical", "arts", "weakness"}:
        physical = max(amount * 0.05, amount - max(0, defense))
        arts = amount * max(0.05, 1 - max(-100, resistance) / 100)
        if kind == "weakness":
            kind = "physical" if physical >= arts else "arts"
        amount = physical if kind == "physical" else arts
    if kind in {"physical", "arts", "true"}:
        amount *= fragile
    if kind == "arts":
        amount *= arts_taken
    amount *= multiplier
    return amount if 0 < amount <= DAMAGE_LIMIT else 0


@dataclass
class Actor:
    spec: Fighter
    sp: float = 0
    next_attack: int = 0
    next_cast: int = 0
    skill_until: int = 0
    ammo: int = 0
    rounds: int = 0
    casts: int = 0
    attacks: int = 0
    damage: float = 0
    damage_samples: list[float] = field(default_factory=list)
    kazimierz_until: int = 0
    summons_due: list[int] = field(default_factory=list)
    trait_layers: dict[str, int] = field(default_factory=dict)
    poison_until: int = 0
    poison_tick: int = 0
    drone_hits: int = 0
    splash_due: dict[int, int] = field(default_factory=dict)
    dot_armed: bool = False
    dot_until: int = 0
    dot_tick: int = 0
    dance_tick: int = 0
    dance_until: int = 0
    dance_attack: float = 0
    dance_stacks: int = 0

    def active(self, frame: int) -> bool:
        return frame < self.skill_until or self.ammo > 0


@dataclass
class Element:
    value: float = 0
    until: int = 0


@dataclass(frozen=True)
class Hit:
    actor: Actor
    kind: str
    amount: float
    chance: float
    attack: float
    primary: bool
    crit: tuple[float, float]
    support_hit: str


# Threshold and periodic bursts on the single leader. Skill-specific elemental
# effects use the same queue as physical and arts packets.
ELEMENTS = {
    "burn": (7000, 0, 10, 0),
    "corrosion": (5000, 0, 10, 0),
    "necrosis": (0, 800, 15, 1),
    "nervous": (6000, 0, 10, 0),
}


class Battle:
    def __init__(self, fighters: list[Fighter], target: Target, layers: dict[str, int],
                 counts: dict[str, int], bond_params: dict[str, dict], seconds: int, *,
                 support_priority: tuple[int, ...] = ()):
        self.target = target
        self.health = target.health
        self.layers = layers.copy()
        self.counts = counts
        self.bond_params = bond_params
        self.end_frame = frames(seconds)
        self.frame = 0
        sample_count = ceil(self.end_frame / DPS_SAMPLE_FRAMES)
        self.actors = [Actor(spec, damage_samples=[0.0] * sample_count, rounds=spec.magazine,
                             summons_due=[frames(s.interval) for s in spec.summons]) for spec in fighters]
        self.actors_by_slot = {actor.spec.slot: actor for actor in self.actors}
        self.support = SupportTimeline(fighters, self.end_frame, support_priority, frames)
        self.num_promoted = sum(f.promoted for f in fighters)
        self.num_solo = sum("soloShip" in f.bonds for f in fighters)
        self.skillful_aura = "skillfulShip" in layers and any("skillfulShip" in f.bonds for f in fighters)
        self.chill_hits = deque()
        self.queue: dict[int, list[Hit]] = defaultdict(list)
        self.sargon_stacks = deque()
        self.sand_owner: Actor | None = None
        self.sand_start = 0
        self.iberia_stacks = deque()
        self.palsy_hits = deque()
        self.elements = {kind: Element() for kind in ELEMENTS}
        self.arcane_hits = 0.0
        self.corrosion_stacks = 0
        self.summon_debuff_until = 0
        self.summon_debuff = 0.0
        self.cold_until = 0
        self.frozen_until = 0
        self.sp_pulses = [(frames(actor.spec.sp_pulse[0]), actor.spec.sp_pulse[1])
                          for actor in self.actors if actor.spec.sp_pulse[0] > 0]
        self.killed = False

    def bond(self, bond_id: str) -> tuple[int, dict]:
        return self.layers.get(bond_id, 0), self.bond_params.get(bond_id, {})

    def powered(self, bond_id: str, minimum=6) -> bool:
        return bond_id in self.layers and self.counts.get(bond_id, 0) >= minimum

    def owns(self, actor: Actor, bond_id: str) -> bool:
        return bond_id in self.layers and bond_id in actor.spec.bonds

    def skill_cost(self, actor: Actor) -> float:
        rate = actor.spec.gear.skill_cost
        if "suntShip" in self.layers and actor.spec.promoted and self.num_promoted >= 5:
            rate *= self.bond("suntShip")[1].get("sp_ratio", 0.7)
        raw = actor.spec.skill.sp_cost
        return min(raw, max(actor.spec.gear.skill_cost_floor, ceil(raw * rate - 1e-8)))

    def recover(self, actor: Actor, amount: float):
        actor.sp = min(self.skill_cost(actor) * actor.spec.skill.charge, actor.sp + amount)

    def skill_end(self, actor: Actor):
        skill = actor.spec.skill
        if skill.frozen_finish_scale and actor.skill_until and self.frame < self.frozen_until:
            self.hit(actor, "arts", self.attack_value(actor, True) * skill.frozen_finish_scale)
            self.frozen_until = 0
        actor.skill_until = 0
        actor.ammo = 0
        if "swiftShip" in self.layers:
            layer, params = self.bond("swiftShip")
            probability = min(1, params.get("base_prob", 0) + layer * params.get("prob_per_stack", 0))
            gain = params.get("normal_sp", 0) if self.owns(actor, "swiftShip") else 0
            if layer >= params.get("power_bond_stack_cnt", 40):
                gain += params.get("power_sp", 0)
            capacity = self.skill_cost(actor) * actor.spec.skill.charge - actor.sp
            self.recover(actor, max(0, min(gain, capacity)) * probability)

    def skill_start(self, actor: Actor, cost: float):
        spec, frame = actor.spec, self.frame
        actor.sp = max(0, actor.sp - cost)
        actor.casts += 1
        if self.owns(actor, "sargonShip"):
            layer, params = self.bond("sargonShip")
            duration = params.get("base_time", 0) + params.get("time_per_stack", 0) * layer
            self.sargon_stacks.append(frame + frames(duration))
            if self.powered("sargonShip") and self.sand_owner is None:
                self.sand_owner, self.sand_start = actor, frame
        if self.owns(actor, "kazimierzShip") and self.powered("kazimierzShip"):
            actor.kazimierz_until = frame + frames(self.bond("kazimierzShip")[1].get("ex_damage_duration", 30))
        for bond_id, gain, maximum in spec.layers_per_skill:
            if bond_id in self.layers:
                accrued = actor.trait_layers.get(bond_id, 0)
                increase = min(gain, max(0, maximum - accrued))
                self.layers[bond_id] += increase
                actor.trait_layers[bond_id] = accrued + increase

    def attack_value(self, actor: Actor, skill: bool = False, *, include_inspire: bool = True) -> float:
        spec, gear = actor.spec, actor.spec.gear
        basic = spec.attack_bonus + self.support.ally_stat(spec.slot, "attack", self.frame)
        if skill or spec.skill.mode == "passive":
            basic += spec.skill.attack
        rate = gear.attack + sum(value * min(count, actor.casts) for value, count in gear.attack_per_skill)
        base_attack = spec.attack
        for trait in spec.bond_scaling:
            if not trait.duration or self.frame < frames(trait.duration):
                stacks = trait.stacks(self.layers)
                rate += stacks * trait.attack
                base_attack += stacks * trait.flat_attack
        if skill:
            rate += gear.active_attack
        for bond_id in ("yanShip", "lethaniaShip", "ursusShip", "preciShip"):
            layer, params = self.bond(bond_id)
            ranged_aura = bond_id == "preciShip" and spec.ranged and self.powered(bond_id, 3)
            if self.owns(actor, bond_id) or ranged_aura:
                rate += params.get("atk_base", params.get("base_atk", 0)) + layer * params.get("atk_per_stack", 0)
        if self.owns(actor, "victoriaShip") and self.powered("victoriaShip"):
            _, params = self.bond("victoriaShip")
            rate += len(spec.equips) * params.get("atk_normal_equip", 0)
            rate += sum(equip.endswith("_b") for equip in spec.equips) * params.get("atk_golden_equip", 0)
        if self.owns(actor, "kazimierzShip"):
            layer, params = self.bond("kazimierzShip")
            ceiling = params.get("base_max_atk_when_born", 0) + layer * params.get("max_atk_when_born_per_stack", 0)
            rate += min(ceiling, len(self.actors) * params.get("atk_when_born", 0))
        if self.owns(actor, "soloShip") and self.num_solo == 1:
            rate += self.bond("soloShip")[1].get("atk", 0)
        if spec.promoted and "suntShip" in self.layers and self.num_promoted >= 2:
            rate += self.bond("suntShip")[1].get("power_atk", 0)
        step, maximum = spec.stacking_attack
        if step:
            seconds = self.frame / FPS
            if skill and spec.skill.duration and actor.skill_until:
                seconds = max(0, (actor.skill_until - frames(spec.skill.duration)) / FPS)
            basic += min(maximum, step * floor(seconds))
        attack = base_attack * max(0, 1 + basic) * max(0, 1 + rate)
        if include_inspire:
            bonuses = []
            for slot, ratio in self.support.inspire_sources(spec.slot, self.frame):
                source = self.actors_by_slot[slot]
                source_attack = self.attack_value(source, source.active(self.frame), include_inspire=False)
                bonuses.append(ratio * source_attack)
            attack += max(bonuses, default=0)
        return attack

    def attack_period(self, actor: Actor, skill: bool):
        spec, gear = actor.spec, actor.spec.gear
        speed = spec.speed + gear.speed + self.support.ally_stat(spec.slot, "speed", self.frame)
        speed += sum(value * min(maximum, floor(self.frame / FPS / period))
                     for value, period, maximum in gear.speed_by_time)
        speed += sum(value * min(maximum, actor.attacks) for value, maximum in gear.speed_per_attack)
        # With no coordinates, assume the formation is within one aura. Overlapping auras do not stack.
        if self.skillful_aura:
            layer, params = self.bond("skillfulShip")
            speed += params.get("base_attack_speed", 0) + layer * params.get("attack_speed_per_stack", 0)
        if self.owns(actor, "siracusaShip"):
            layer, params = self.bond("siracusaShip")
            if self.frame < frames(params.get("base_duration", 0) + layer * params.get("duration_per_stack", 0)):
                speed += params.get("base_attack_speed", 0) + layer * params.get("attack_speed_per_stack", 0)
        if self.owns(actor, "sargonShip"):
            _, params = self.bond("sargonShip")
            speed += min(params.get("max_buff_stack_cnt", 0), len(self.sargon_stacks)) * params.get("base_attack_speed", 0)
        layer, params = self.bond("raidShip")
        if layer >= params.get("power_bond_stack_cnt", 50):
            speed += params.get("power_attack_speed", 0)
        interval = spec.interval
        for trait in spec.bond_scaling:
            if trait.speed:
                speed += trait.speed * trait.stacks(self.layers)
        if skill or spec.skill.mode == "passive":
            remaining = (actor.skill_until - self.frame) / frames(spec.skill.duration) if spec.skill.decaying_speed else 1
            speed += spec.skill.speed * max(0, min(1, remaining))
            interval += spec.skill.interval_delta
            if skill:
                speed = (speed + gear.active_speed) * gear.skill_speed
        return frames(max(0.05, interval) * 100 / min(600, max(20, speed)))

    def damage_multiplier(self, actor: Actor) -> float:
        rate = actor.spec.gear.distance_multiplier if actor.spec.ranged else 1.0
        threshold, bonus = actor.spec.execute_bonus
        if bonus and self.target.health:
            rate *= 1 + bonus * min(1, (1 - self.health / self.target.health) / (1 - threshold))
        if self.owns(actor, "victoriaShip") and actor.spec.equips:
            layer, params = self.bond("victoriaShip")
            rate *= params.get("base_damage_scale", 1) + layer * params.get("damage_scale_per_stack", 0)
        if self.owns(actor, "kjeragShip"):
            layer, params = self.bond("kjeragShip")
            period = frames(params.get("bond_eff_kjerag[storm].interval", 25))
            cold = self.powered("kjeragShip") and self.frame >= period and (
                self.frame % period < frames(params.get("bond_eff_kjerag[storm].base_time", 0)
                                             + layer * params.get("bond_eff_kjerag[storm].time_per_stack", 0)))
            chilled = cold or self.frame < max(self.cold_until, self.frozen_until)
            uptime = 1 if chilled else 1 - prod(miss for _, miss in self.chill_hits)
            base = params.get("base_damage_scale", 1)
            enhanced = params.get("base_ex_damage_scale", 1) + layer * params.get("ex_damage_scale_per_stack", 0)
            rate *= base + uptime * (enhanced - base)
        if self.owns(actor, "emptyShip"):
            key = "damage_scale_extra" if actor.spec.promoted else "damage_scale_normal"
            rate *= self.bond("emptyShip")[1].get(key, 1)
        for start, duration, interval, change in actor.spec.gear.fading_damage:
            steps = floor(max(0, self.frame / FPS - duration) / interval)
            rate *= max(1, start + steps * change)
        if actor.spec.gear.element_multiplier != 1 and any(self.frame < gauge.until for gauge in self.elements.values()):
            rate *= actor.spec.gear.element_multiplier
        return rate

    def effective_armor(self, actor: Actor, enemy: dict[str, dict[str, float]]) -> tuple[float, float]:
        defense = max(0, self.target.defense - 120 * self.corrosion_stacks - sum(enemy.get("def_flat", {}).values()))
        resistance = self.target.resistance
        if self.powered("arcaneShip", 3):
            layer, params = self.bond("arcaneShip")
            cap = max(params.get("magic_res_max_min", -100),
                      params.get("magic_res_max_base", -30) + layer * params.get("magic_res_max_per_stack", 0))
            resistance += max(cap, self.arcane_hits * params.get("magic_res_add", -1))
        if self.frame < self.elements["burn"].until:
            resistance -= 20
        resistance -= sum(enemy.get("res_flat", {}).values())
        if resistance > 0:
            resistance *= prod(1 - rate for rate in enemy.get("res", {}).values())
        defense *= prod(1 - rate for rate in enemy.get("def", {}).values())
        if self.frame < self.summon_debuff_until:
            defense *= 1 - self.summon_debuff
        defense = max(0, defense - actor.spec.ignore_def) * (1 - actor.spec.defense_penetration)
        if resistance > 0:
            ignore = actor.spec.ignore_res + (actor.spec.skill.ignore_res if actor.active(self.frame) else 0)
            if dance := actor.spec.carlton_dance:
                ignore += actor.dance_stacks * dance.ignore_per_stack
            resistance = max(0, resistance - ignore)
        if resistance > 0:
            resistance *= 1 - actor.spec.resistance_penetration
        if self.powered("preciShip", 3) and (self.owns(actor, "preciShip") or actor.spec.ranged):
            _, params = self.bond("preciShip")
            defense *= 1 - params.get("power_def_penetrate", 0)
            if resistance > 0:
                resistance *= 1 - params.get("power_magic_resist_penetrate", 0)
        return defense, resistance

    def add_element(self, actor, kind, amount, chance=1):
        gauge = self.elements[kind]
        if self.frame < gauge.until:
            return
        gauge.value += amount * chance
        if gauge.value < 2000:
            return
        gauge.value = 0
        burst, tick, duration, interval = ELEMENTS[kind]
        gauge.until = self.frame + frames(duration)
        if kind == "corrosion":
            self.corrosion_stacks += 1
        if burst:
            self.hit(actor, "element", burst)
        if tick:
            for offset in range(frames(interval), frames(duration) + 1, frames(interval)):
                self.enqueue(self.frame + offset, actor, "element", tick)

    def apply_chill(self, duration: float, extend_until: int):
        until = self.frame + frames(duration)
        if self.target.freeze_immune or self.frame >= self.cold_until:
            self.cold_until = max(self.cold_until, until)
        else:
            self.frozen_until = max(self.frozen_until, until, self.cold_until, extend_until)
            self.cold_until = 0

    def expected_packet(self, actor: Actor, kind: str, amount: float,
                        crit: tuple[float, float], primary: bool) -> tuple[float, float]:
        """Calculate damage and valid-hit probability once per damage segment."""
        health_ratio = self.health / self.target.health if self.target.health > 0 else 1
        frozen = self.frame < self.frozen_until
        condition = "frozen" if frozen else "cold" if self.frame < self.cold_until else ""
        enemy = self.support.enemy_stats(self.frame, health_ratio, condition)
        if frozen:
            enemy.setdefault("res_flat", {})["frozen"] = 15
        defense, resistance = self.effective_armor(actor, enemy)
        multiplier = self.damage_multiplier(actor)
        steady = self.bond("steadShip")[1].get("damage_scale", 1) if self.powered("steadShip", 3) else 1
        fragile = max(steady, 1 + max(enemy.get("fragile", {}).values(), default=0))
        arts_taken = (1 + max(enemy.get("arts_fragile", {}).values(), default=0)) * prod(
            1 + rate for rate in enemy.get("arts_taken", {}).values())

        flat = sum(enemy.get("arts_flat", {}).values()) if kind == "arts" else 0

        def packet(raw, armor, res):
            return packet_damage(kind, raw + flat, armor, res, multiplier, fragile=fragile, arts_taken=arts_taken)

        probability, critical_scale = crit
        pierce_chance, pierce_scale = actor.spec.piercing
        gear = actor.spec.gear
        procs = gear.attack_procs if primary else ()
        if not probability and not pierce_chance and not procs and not (gear.penetration and self.palsy_hits):
            damage = packet(amount, defense, resistance)
            return damage, float(damage > 0)
        outcomes = []
        remaining = 1.0
        for chance, scale in sorted(procs, key=lambda pair: pair[1], reverse=True):
            outcomes.append((amount * scale, remaining * chance))
            remaining *= 1 - chance
        outcomes.append((amount, remaining))

        def average(armor, res):
            variants = [(raw, armor, weight * (1 - probability)) for raw, weight in outcomes]
            if probability:
                variants += [(raw * critical_scale, armor, weight * probability) for raw, weight in outcomes]
            if pierce_chance and kind in {"physical", "weakness"}:
                variants = ([(raw, base, weight * (1 - pierce_chance)) for raw, base, weight in variants]
                            + [(raw, base * (1 - pierce_scale), weight * pierce_chance)
                               for raw, base, weight in variants])
            packets = [(packet(raw, base, res), weight) for raw, base, weight in variants]
            return sum(damage * weight for damage, weight in packets), sum(weight for damage, weight in packets if damage)

        expected, valid = average(defense, resistance)
        if gear.penetration and self.palsy_hits and kind in {"physical", "arts", "weakness"}:
            uptime = 1 - prod(remaining for _, remaining in self.palsy_hits)
            pen_def = prod(1 - value[1] for value in gear.penetration)
            pen_res = prod(1 - value[2] for value in gear.penetration)
            pierced_resistance = resistance * pen_res if resistance > 0 else resistance
            pierced, pierced_valid = average(defense * pen_def, pierced_resistance)
            expected += uptime * (pierced - expected)
            valid += uptime * (pierced_valid - valid)
        return expected, valid

    def hit(self, actor: Actor, kind: str, amount: float, chance: float = 1, *,
            attack: float = 0, primary: bool = False, crit: tuple[float, float] = (0, 1), support_hit: str = ""):
        if self.killed or not kind or chance <= 0 or amount <= 0:
            return
        gear = actor.spec.gear
        if gear.weakness and kind in {"physical", "arts"}:
            kind = "weakness"
        if support_hit:
            self.support.activate(actor.spec.slot, "before_hit", self.frame)
        packet, hit_probability = self.expected_packet(actor, kind, amount, crit, primary)
        damage = packet * chance
        effective = hit_probability * chance
        if damage <= 0:
            return
        if self.target.boss:
            damage = min(damage, self.health)
            self.health -= damage
        actor.damage += damage
        actor.damage_samples[(self.frame - 1) // DPS_SAMPLE_FRAMES] += damage
        if self.health <= 1e-8 and self.target.boss:
            self.killed = True
            return
        if support_hit:
            self.support.activate(actor.spec.slot, "attack_hit", self.frame)
            skill = actor.spec.skill
            chill = actor.spec.chill_duration
            if support_hit == "skill_hit":
                self.support.activate(actor.spec.slot, "skill_hit", self.frame)
                chill = skill.chill_duration or chill
            if chill:
                extend = actor.skill_until + 1 if skill.frozen_finish_scale and actor.active(self.frame) else 0
                self.apply_chill(chill, extend)
        if kind != "element":
            self.arcane_hits += effective
            for probability, duration in gear.chill:
                self.chill_hits.append((self.frame + frames(duration), 1 - effective * probability))
        if kind == "arts" and gear.burn:
            self.add_element(actor, "burn", damage * gear.burn)
        if gear.penetration and kind != "element":
            probability = 1 - prod(1 - value[0] for value in gear.penetration)
            self.palsy_hits.append((self.frame + frames(5), 1 - effective * probability))
        if not primary or not attack:
            return
        if actor.spec.poison[0]:
            if self.frame >= actor.poison_until:
                actor.poison_tick = self.frame + FPS
            actor.poison_until = self.frame + frames(actor.spec.poison[1])
        if self.owns(actor, "arcaneShip"):
            layer, params = self.bond("arcaneShip")
            self.hit(actor, "arts", attack * (params.get("atk_base", 0) + layer * params.get("atk_per_stack", 0)),
                     effective)
        if self.owns(actor, "iberiaShip"):
            stacks = self.iberia_stacks
            stacks.append((self.frame, actor, attack, effective))
            excess = sum(weight for _, _, _, weight in stacks) - 10
            while excess > 1e-8:
                time, owner, base, weight = stacks.popleft()
                if weight > excess:
                    stacks.appendleft((time, owner, base, weight - excess))
                excess -= weight
            layer, params = self.bond("iberiaShip")
            if self.powered("iberiaShip"):
                self.hit(actor, "arts", attack * params.get("atk_scale", 0), effective * params.get("prob_base", 0))
        if self.owns(actor, "yanShip") and self.powered("yanShip"):
            _, params = self.bond("yanShip")
            for element in ELEMENTS:
                self.add_element(actor, element, attack * params.get("ex_atk_scale_base", 0), effective / len(ELEMENTS))
        for extra in gear.extra_damage:
            self.hit(actor, extra.kind, attack * extra.scale, effective * extra.chance)
        if self.frame < actor.kazimierz_until:
            self.hit(actor, "true", attack * self.bond("kazimierzShip")[1].get("ex_atk_scale_base", 0), effective)
        if self.owns(actor, "siracusaShip") and self.powered("siracusaShip"):
            layer, params = self.bond("siracusaShip")
            duration = params.get("base_duration", 0) + layer * params.get("duration_per_stack", 0)
            if self.frame < frames(duration + params.get("end_duration", 0)):
                self.hit(actor, "true", params.get("base_damage", 0) + layer * params.get("damage_per_stack", 0),
                         effective * params.get("prob", 0))

    def enqueue(self, frame, actor, kind, amount, chance=1, attack=0, primary=False, crit=(0, 1), support_hit=""):
        if frame <= self.end_frame:
            self.queue[frame].append(Hit(actor, kind, amount, chance, attack, primary, crit, support_hit))

    def damage_action(self, actor, attack, kind, scale, count=1, gap=0, support_hit=""):
        crit = actor.spec.crit
        for idx in range(count):
            delay = frames(idx * gap) if gap and idx else 0
            if delay:
                self.enqueue(self.frame + delay, actor, kind, attack * scale, attack=attack, primary=True, crit=crit,
                             support_hit=support_hit)
            else:
                self.hit(actor, kind, attack * scale, attack=attack, primary=True, crit=crit, support_hit=support_hit)

    def health_damage(self, actor: Actor, skill: Skill):
        if skill.current_health_scale or skill.max_health_scale:
            amount = self.health * skill.current_health_scale + self.target.health * skill.max_health_scale
            self.hit(actor, skill.health_damage_type, max(amount, self.attack_value(actor, True) * skill.health_floor_scale))

    def activate(self, actor: Actor, cost):
        spec, frame = actor.spec, self.frame
        skill = spec.skill
        self.skill_start(actor, cost)
        if skill.mode == "buff":
            actor.skill_until = self.end_frame + 1 if skill.permanent else frame + frames(skill.duration)
            if skill.frozen_finish_scale and frame < self.frozen_until:
                self.frozen_until = max(self.frozen_until, actor.skill_until + 1)
        if skill.opening_arts:
            self.damage_action(actor, self.attack_value(actor), "arts", skill.opening_arts, support_hit="skill_hit")
        if spec.cast_strike[0]:
            self.damage_action(actor, self.attack_value(actor), "physical", spec.cast_strike[0])
            self.apply_chill(spec.cast_strike[1], 0)
        if spec.after_cast_dot[0]:
            actor.dot_armed = True
        self.support.activate(spec.slot, "skill", frame, actor.skill_until)
        if skill.carlton_splash:
            actor.next_attack = frame
        elif skill.mode == "buff" and actor.next_attack > frame:
            actor.next_attack = min(actor.next_attack, frame + self.attack_period(actor, True))
        if skill.mode == "ammo":
            actor.ammo = skill.ammo
        for periodic in (skill.periodic, skill.added_periodic):
            if not periodic:
                continue
            step, duration, scale, kind = periodic
            attack = self.attack_value(actor, True)
            for offset in range(frames(step), frames(duration) + 1, frames(step)):
                self.enqueue(frame + offset, actor, kind or spec.damage_type, attack * scale, attack=attack, primary=True,
                             support_hit="skill_hit")
        if skill.mode == "burst":
            # Instant casts can refill immediately via Swift. Respect the firing
            # cycle (or the duration of an existing ally effect) before recasting.
            if skill.lock_attack:
                actor.next_attack = frame + self.attack_period(actor, False)
                actor.next_cast = actor.next_attack
            elif skill.support:
                actor.next_cast = frame + frames(max(effect.duration for effect in skill.support))
            elif not skill.animation:
                actor.next_cast = frame + FPS
            if skill.burst and not skill.periodic:
                attack = self.attack_value(actor, True)
                kind = skill.damage_type or spec.damage_type
                if kind:
                    self.damage_action(actor, attack, kind, skill.scale, skill.hits, skill.hit_gap, "skill_hit")
            self.health_damage(actor, skill)
            if skill.animation:
                actor.skill_until = frame + frames(skill.animation)
                actor.next_attack = max(actor.next_attack, actor.skill_until)
            else:
                self.skill_end(actor)
            for index, summon in enumerate(spec.summons):
                if summon.duration and frame / FPS % (summon.duration + summon.redeploy) < summon.duration:
                    scale = skill.scale * (summon.attack or self.attack_value(actor))
                    self.damage_action(actor, scale, summon.damage_type, 1, skill.hits, skill.hit_gap)
        elif skill.mode in {"buff", "ammo"}:
            self.health_damage(actor, skill)

    def attack(self, actor: Actor, cost: float, ready: bool):
        spec, frame = actor.spec, self.frame
        skill = spec.skill
        next_hit = ready and skill.mode == "next"
        if next_hit:
            self.skill_start(actor, cost)
            self.support.activate(spec.slot, "skill", frame)
        active = actor.active(frame) or next_hit
        kind = (skill.damage_type if active else None) or spec.damage_type
        if kind:
            scale, hits = (skill.scale, skill.hits) if active else (spec.normal_scale, spec.hits)
            attack = self.attack_value(actor, active)
            support_hit = "skill_hit" if active else "attack_hit"
            self.damage_action(actor, attack, kind, scale, hits, skill.hit_gap if active else 0, support_hit)
            for extra in spec.attack_extras:
                self.hit(actor, extra.kind, attack * extra.scale, extra.chance, attack=attack, primary=True)
            if actor.dot_armed:
                actor.dot_armed = False
                if frame >= actor.dot_until:
                    actor.dot_tick = frame + FPS
                actor.dot_until = frame + frames(spec.after_cast_dot[0])
            if spec.drone:
                initial, step, maximum = spec.drone
                drone_scale = min(maximum, initial + step * actor.drone_hits)
                self.damage_action(actor, attack, kind, scale * drone_scale, hits, skill.hit_gap if active else 0)
                actor.drone_hits += hits
            if active:
                # One boss, with Carlton in the splash area. Defeating multiple
                # tokens refreshes the same effect, never parallel damage streams.
                dance = spec.carlton_dance
                if dance and attack * skill.carlton_splash >= dance.token_hp:
                    if frame >= actor.dance_until:
                        actor.dance_tick = frame + frames(dance.interval)
                    actor.dance_until = frame + frames(dance.duration)
                    actor.dance_attack = attack
                if skill.bonus_arts:
                    self.hit(actor, "arts", attack * skill.bonus_arts, attack=attack, primary=True)
                for extra in spec.skill_bonus_damage:
                    self.hit(actor, extra.kind, attack * extra.scale, extra.chance)
            for i, (minimum, probability, splash_scale, cooldown) in enumerate(spec.gear.splash):
                if actor.attacks >= minimum and frame >= actor.splash_due.get(i, 0):
                    self.hit(actor, "physical", attack * splash_scale, probability, attack=attack)
                    actor.splash_due[i] = frame + frames(cooldown)
            actor.attacks += 1
            if not active and self.target.boss and spec.sp_on_elite_hit:
                self.recover(actor, spec.sp_on_elite_hit)
        if not active and skill.sp_type == "attack" and (kind or skill.charge_by_healing):
            self.recover(actor, skill.sp_gain)
        if actor.ammo:
            actor.ammo -= 1
            if not actor.ammo:
                self.skill_end(actor)
        if next_hit:
            self.skill_end(actor)
        actor.next_attack = frame + self.attack_period(actor, active and not next_hit and actor.active(frame))
        if spec.magazine and not active:
            actor.rounds -= 1
            if not actor.rounds:
                actor.next_attack += frames(spec.interval)
                actor.rounds = spec.reload_count

    def step(self, actor: Actor):
        frame = self.frame
        dance = actor.spec.carlton_dance
        if dance and frame == actor.dance_tick and frame <= actor.dance_until:
            # Each successful tick can trigger on-damage equipment. Only the
            # tick itself adds a resistance-ignore stack, after resolving it.
            before = actor.damage
            self.hit(actor, "arts", actor.dance_attack * dance.scale, attack=actor.dance_attack, primary=True)
            if actor.damage > before:
                actor.dance_stacks = min(dance.max_stacks, actor.dance_stacks + 1)
            actor.dance_tick += frames(dance.interval)
        if frame == actor.dot_tick and frame <= actor.dot_until:
            attack = self.attack_value(actor, actor.active(frame))
            self.hit(actor, "arts", attack * actor.spec.after_cast_dot[1], attack=attack, primary=True)
            actor.dot_tick += FPS
        if frame == actor.poison_tick and frame <= actor.poison_until:
            self.hit(actor, "arts", actor.spec.poison[0])
            actor.poison_tick += FPS
        if self.killed:
            return
        if actor.skill_until and frame >= actor.skill_until:
            self.skill_end(actor)
            if self.killed:
                return
        spec = actor.spec
        skill = spec.skill
        cost = self.skill_cost(actor)
        if not actor.active(frame) and skill.sp_type == "time":
            sp_rate = self.support.ally_stat(spec.slot, "sp_rate", frame)
            for trait in spec.bond_scaling:
                if trait.sp_rate:
                    sp_rate += trait.sp_rate * trait.stacks(self.layers)
            self.recover(actor, (skill.sp_gain + spec.gear.sp_per_second + sp_rate) / FPS)
        ready = (cost > 0 and actor.sp + 1e-8 >= cost and not actor.active(frame) and frame >= actor.next_cast
                 and (not skill.max_casts or actor.casts < skill.max_casts))
        if ready and skill.mode in {"buff", "burst", "ammo"}:
            self.activate(actor, cost)
        if not self.killed and actor.next_attack <= frame and not (skill.stops_attacks and actor.active(frame)):
            self.attack(actor, cost, ready)
        for index, summon in enumerate(spec.summons):
            if frame < actor.summons_due[index]:
                continue
            actor.summons_due[index] = frame + frames(summon.interval)
            if summon.duration and frame / FPS % (summon.duration + summon.redeploy) >= summon.duration:
                continue
            attack = summon.attack or self.attack_value(actor, actor.active(frame))
            self.damage_action(actor, attack, summon.damage_type, summon.scale or 1, summon.count)
            if summon.defense_reduction:
                self.summon_debuff = max(self.summon_debuff if frame < self.summon_debuff_until else 0,
                                         summon.defense_reduction)
                self.summon_debuff_until = frame + 4 * FPS

    def tick_terrain(self):
        frame = self.frame
        while self.chill_hits and self.chill_hits[0][0] <= frame:
            self.chill_hits.popleft()
        while self.sargon_stacks and self.sargon_stacks[0] <= frame:
            self.sargon_stacks.popleft()
        if self.sand_owner and (frame - self.sand_start) % FPS == 0:
            elapsed = frame - self.sand_start
            layer, params = self.bond("sargonShip")
            if elapsed > 0 and elapsed % (FPS * 5) == 0:
                self.hit(self.sand_owner, "arts", min(params.get("sand_cap", 1e9),
                         params.get("sand_base", 0) + layer * params.get("sand_per_layer", 0)))
            if elapsed and self.sand_owner.active(frame):
                self.hit(self.sand_owner, "arts", min(params.get("sand_cap", 1e9),
                         params.get("sand_active_base", 0) + layer * params.get("sand_active_per_layer", 0)))
        while self.palsy_hits and self.palsy_hits[0][0] <= frame:
            self.palsy_hits.popleft()
        if self.sp_pulses:
            recharge = sum(amount for period, amount in self.sp_pulses if frame % period == 0)
            if recharge:
                for actor in self.actors:
                    if actor.spec.profession == "SNIPER" and actor.spec.skill.sp_type == "attack" and not actor.active(frame):
                        self.recover(actor, recharge)
        if frame % FPS == 0 and self.iberia_stacks:
            layer, params = self.bond("iberiaShip")
            while self.iberia_stacks and self.iberia_stacks[0][0] + frames(params.get("dot_duration", 10)) < frame:
                self.iberia_stacks.popleft()
            scale = params.get("dot_atk_scale_base", 0) + layer * params.get("dot_atk_scale_per_stack", 0)
            scale *= 2 if self.powered("iberiaShip") else 1
            for _, owner, attack, chance in self.iberia_stacks:
                self.hit(owner, "arts", attack * scale, chance)

    def run(self) -> Result:
        for actor in self.actors:
            spec = actor.spec
            actor.next_attack = self.attack_period(actor, False)
            initial_sp = spec.skill.initial_sp + spec.gear.initial_sp
            if self.owns(actor, "soloShip") and self.num_solo == 1:
                initial_sp += self.bond("soloShip")[1].get("sp", 0)
            self.recover(actor, initial_sp)
            if self.owns(actor, "kazimierzShip") and self.powered("kazimierzShip"):
                actor.kazimierz_until = frames(self.bond("kazimierzShip")[1].get("ex_damage_duration", 30))
            for extra in spec.deploy_damage:
                self.enqueue(1, actor, extra.kind, self.attack_value(actor) * extra.scale, extra.chance)
        for frame in range(1, self.end_frame + 1):
            self.frame = frame
            for hit in self.queue.pop(self.frame, ()):
                self.hit(hit.actor, hit.kind, hit.amount, hit.chance, attack=hit.attack, primary=hit.primary,
                         crit=hit.crit, support_hit=hit.support_hit)
            if not self.killed:
                self.tick_terrain()
            for actor in self.actors:
                if self.killed:
                    break
                self.step(actor)
            if self.killed:
                break
        sample_lengths = [min(DPS_SAMPLE_FRAMES, self.frame - start)
                          for start in range(0, self.frame, DPS_SAMPLE_FRAMES)]
        dps_series = {
            actor.spec.slot: tuple(damage * FPS / length for damage, length in zip(actor.damage_samples, sample_lengths))
            for actor in self.actors
        }
        return Result({actor.spec.slot: actor.damage for actor in self.actors},
                      {actor.spec.slot: actor.attacks for actor in self.actors}, self.frame, self.killed, dps_series)
