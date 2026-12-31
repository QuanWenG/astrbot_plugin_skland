"""Ally buffs and enemy debuffs for the shared Stronghold timeline."""

from collections import defaultdict
from dataclasses import dataclass


@dataclass(frozen=True)
class SupportEffect:
    group: str
    stats: dict[str, float]
    trigger: str = "always"
    duration: float = 0
    enemy: bool = False
    assumed_range: bool = False
    cap: int = 0  # Number of other allies, in addition to the source if eligible.
    include_self: bool = False
    professions: tuple[str, ...] = ()
    faction: str = ""
    below_hp: float = 0
    delay: float = 0
    condition: str = ""
    max_stacks: int = 1


@dataclass
class SupportWindow:
    effect: SupportEffect
    source: int
    duration: int
    since: int = 0
    until: int = 0
    stacks: int = 1

    def active(self, frame: int) -> bool:
        return self.since <= frame < self.until


class SupportTimeline:
    def __init__(self, fighters, end_frame: int, priority: tuple[int, ...], to_frames):
        self.windows_by_trigger = defaultdict(list)
        self.ally_windows = defaultdict(list)
        self.enemy_windows = []
        self.assumed_slots = set()
        order = {slot: index for index, slot in enumerate(priority)}
        for source in fighters:
            for effect in source.support_effects:
                duration = to_frames(effect.duration) if effect.duration > 0 else 0
                window = SupportWindow(effect, source.slot, duration, to_frames(effect.delay) if effect.delay else 0)
                if effect.enemy:
                    self.enemy_windows.append(window)
                    if effect.assumed_range:
                        self.assumed_slots.update(fighter.slot for fighter in fighters)
                else:
                    eligible = [f for f in fighters
                                if (not effect.professions or f.profession in effect.professions)
                                and (not effect.faction or effect.faction in f.factions)]
                    recipients = [f.slot for f in eligible if f.slot != source.slot]
                    if effect.cap:
                        recipients = sorted((slot for slot in recipients if slot in order), key=order.__getitem__)
                        recipients = recipients[:effect.cap]
                    if effect.include_self and source in eligible:
                        recipients.append(source.slot)
                    for slot in recipients:
                        self.ally_windows[slot].append(window)
                    if effect.assumed_range:
                        self.assumed_slots.update(recipients)
                if effect.trigger == "always":
                    window.until = end_frame + 1
                else:
                    self.windows_by_trigger[source.slot, effect.trigger].append(window)

    def activate(self, source: int, trigger: str, frame: int, until: int = 0):
        for window in self.windows_by_trigger.get((source, trigger), ()):
            if window.effect.max_stacks > 1:
                window.stacks = min(window.stacks + 1, window.effect.max_stacks) if window.active(frame) else 1
            window.until = frame + window.duration if window.duration else until

    def ally_stat(self, slot: int, stat: str, frame: int) -> float:
        values = {}
        for window in self.ally_windows.get(slot, ()):
            if window.active(frame) and (value := window.effect.stats.get(stat, 0)):
                group = window.effect.group
                values[group] = max(values.get(group, 0), value)
        if stat == "sp_rate":
            return max(values.values(), default=0)
        return sum(values.values())

    def inspire_sources(self, slot: int, frame: int) -> list[tuple[int, float]]:
        sources = [(window.source, rate) for window in self.ally_windows.get(slot, ())
                   if window.active(frame) and (rate := window.effect.stats.get("inspire", 0))]
        highest_rate = max((rate for _, rate in sources), default=0)
        return [(source, rate) for source, rate in sources if rate == highest_rate]

    def enemy_stats(self, frame: int, health_ratio: float, condition: str) -> dict[str, dict[str, float]]:
        stats = {}
        for window in self.enemy_windows:
            if not window.active(frame):
                continue
            effect = window.effect
            if effect.below_hp and health_ratio >= effect.below_hp:
                continue
            if effect.condition and effect.condition != condition:
                continue
            for stat, value in effect.stats.items():
                groups = stats.setdefault(stat, {})
                groups[effect.group] = max(groups.get(effect.group, 0), value * window.stacks)
        return stats
