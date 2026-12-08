"""Training room observations and one reminder per observed mastery session."""

from dataclasses import dataclass

from .models import MasterySubscription
from .qq_message import PrivateDeliveryError

MASTERY_PRIVATE_HINT = "请将 Bot 添加到私聊并开启允许主动发送，再执行 /专精提醒测试。"


@dataclass(frozen=True, slots=True)
class MasteryTraining:
    trainee_id: str
    trainee_name: str | None
    target_skill: int
    remaining_seconds: int
    specialize_level: int | None


def _integer(value) -> int:
    if isinstance(value, bool):
        raise ValueError("训练室数据格式异常")
    return int(str(value))


def _specialize_level(card: dict, trainee_id: str, target_skill: int) -> int | None:
    chars = card.get("chars")
    if not isinstance(chars, list):
        return None
    operator = next((char for char in chars if isinstance(char, dict) and char.get("charId") == trainee_id), {})
    skills = operator.get("skills")
    if not isinstance(skills, list) or len(skills) <= target_skill:
        return None
    skill = skills[target_skill]
    if not isinstance(skill, dict):
        return None
    try:
        level = _integer(skill.get("specializeLevel"))
    except ValueError:
        return None
    return level if 0 <= level <= 3 else None


def parse_training(card: dict) -> MasteryTraining | None:
    """Read the countdown, returning None for an explicitly idle room."""
    building = card.get("building")
    if not isinstance(building, dict) or "training" not in building:
        raise ValueError("训练室数据缺失")
    training = building["training"]
    if training is None:
        return None
    if not isinstance(training, dict) or "trainee" not in training:
        raise ValueError("训练室数据格式异常")
    trainee = training["trainee"]
    if trainee is None:
        return None
    if not isinstance(trainee, dict):
        raise ValueError("训练干员数据格式异常")
    target_skill = _integer(trainee.get("targetSkill"))
    if target_skill == -1:
        return None
    trainee_id = trainee.get("charId")
    remaining = _integer(training.get("remainSecs"))
    if target_skill not in (0, 1, 2) or not isinstance(trainee_id, str) or not trainee_id.strip() or remaining < 0:
        raise ValueError("训练目标或倒计时异常")
    info_map = card.get("charInfoMap")
    info = info_map.get(trainee_id) if isinstance(info_map, dict) else None
    name = info.get("name") if isinstance(info, dict) else None
    return MasteryTraining(
        trainee_id, name.strip() if isinstance(name, str) and name.strip() else None,
        target_skill, remaining, _specialize_level(card, trainee_id, target_skill),
    )


def training_changes(sub: MasterySubscription, training: MasteryTraining | None, *, observed_at: float) -> dict:
    changes = {"last_checked": observed_at}
    if training is None:
        if sub.trainee_id is None:
            return changes
        changes.update(trainee_id=None, trainee_name=None, target_skill=None, specialize_level=None,
                       remaining_seconds=None, expected_at=None)
        new_round = True
    else:
        same_target = (training.trainee_id, training.target_skill) == (sub.trainee_id, sub.target_skill)
        level_advanced = (training.specialize_level is not None and sub.specialize_level is not None
                          and training.specialize_level > sub.specialize_level)
        remaining = training.remaining_seconds
        new_round = not same_target or (remaining > 0 and (sub.remaining_seconds == 0 or level_advanced))
        expected_at = None
        if remaining > 0:
            # Repeated countdowns can be the same Skland snapshot. Keep the first deadline.
            if new_round or remaining != sub.remaining_seconds or sub.expected_at is None:
                expected_at = observed_at + remaining
            else:
                expected_at = sub.expected_at
        level = training.specialize_level
        if not new_round and (level is None or (sub.specialize_level is not None and level < sub.specialize_level)):
            level = sub.specialize_level
        changes.update(trainee_id=training.trainee_id,
                       trainee_name=training.trainee_name or (sub.trainee_name if same_target else None),
                       target_skill=training.target_skill, specialize_level=level,
                       remaining_seconds=remaining, expected_at=expected_at)
    if new_round:
        changes.update(notified=False, retry_at=0)
        if not sub.blocked:
            changes["last_error"] = ""
    return changes


def training_title(sub: MasterySubscription) -> str:
    return f"{sub.trainee_name or sub.trainee_id}的第{sub.target_skill + 1}技能专精"


def mastery_delivery_error(exc: Exception, default: str) -> PrivateDeliveryError:
    if isinstance(exc, PrivateDeliveryError):
        if exc.blocked:
            return PrivateDeliveryError(MASTERY_PRIVATE_HINT, blocked=True)
        return exc
    return PrivateDeliveryError(default)
