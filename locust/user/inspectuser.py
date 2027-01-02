from __future__ import annotations

import inspect
from collections import defaultdict
from functools import partial
from json import dumps

from ..dispatch import _kl_generator
from .task import TaskSet
from .users import User


def print_task_ratio(user_classes, num_users, total):
    """
    This function calculates the task ratio of users based on the user total count.
    """
    d = get_ratio(user_classes, _calc_distribution(user_classes, num_users), total)
    _print_task_ratio(d)


def print_task_ratio_json(user_classes, num_users):
    d = _calc_distribution(user_classes, num_users)
    task_data = {
        "per_class": get_ratio(user_classes, d, False),
        "total": get_ratio(user_classes, d, True),
    }

    print(dumps(task_data, indent=4))


def _calc_distribution(user_classes, num_users):
    fixed_count = sum(u.fixed_count for u in user_classes if u.fixed_count)
    total_weight = sum(u.weight for u in user_classes if not u.fixed_count)
    num_users = num_users or (total_weight if not fixed_count else 1)
    weighted_count = num_users - fixed_count
    weighted_count = max(0, weighted_count)
    user_classes_count = {u.__name__: u.fixed_count for u in user_classes}

    # Pick weighted users the way the dispatcher does, so the counts match a real run.
    weighted_users = _kl_generator((u.__name__, u.weight) for u in user_classes if not u.fixed_count)
    for _ in range(int(weighted_count)):
        name = next(weighted_users)
        if name is None:
            break
        user_classes_count[name] += 1

    return user_classes_count


def _print_task_ratio(x, level=0):
    padding = 2 * " " * level
    for k, v in x.items():
        ratio = v.get("ratio", 1)
        print(" %-10s %-50s" % (padding + "%-6.1f" % (ratio * 100), padding + k))
        if "tasks" in v:
            _print_task_ratio(v["tasks"], level + 1)


def get_ratio(user_classes: list[type[User]], user_spawned: dict[str, int], total: bool) -> dict[str, dict[str, float]]:
    user_count = sum(user_spawned.values()) or 1
    ratio_percent: dict[type[User], float] = {u: user_spawned.get(u.__name__, 0) / user_count for u in user_classes}

    task_dict: dict[str, dict[str, float]] = {}
    for u, r in ratio_percent.items():
        d = {"ratio": r}
        d["tasks"] = _get_task_ratio(u.tasks, total, r)
        task_dict[u.__name__] = d

    return task_dict


def _get_task_ratio(tasks, total, parent_ratio):
    parent_ratio = parent_ratio if total else 1.0
    ratio = defaultdict(int)
    for task in tasks:
        ratio[task] += 1

    ratio_percent = {t: r * parent_ratio / len(tasks) for t, r in ratio.items()}

    task_dict = {}
    for t, r in ratio_percent.items():
        entry = {"ratio": r}
        if inspect.isclass(t) and issubclass(t, TaskSet):
            entry["tasks"] = _get_task_ratio(t.tasks, total, r)
        _add_task_ratio(task_dict, _get_task_name(t), entry, total)

    return task_dict


def _add_task_ratio(task_dict, name, entry, total):
    # different tasks can share a name (e.g. two lambdas, or two TaskSet classes called Group),
    # so add up their ratios and merge their sub-tasks, so that nothing is lost
    d = task_dict.get(name)
    if d is None:
        task_dict[name] = entry
        return
    if total:
        if "tasks" in entry:
            sub_tasks = d.setdefault("tasks", {})
            for sub_name, sub_entry in entry["tasks"].items():
                _add_task_ratio(sub_tasks, sub_name, sub_entry, total)
    elif "tasks" in d or "tasks" in entry:
        # here the sub-task ratios are relative to their parent, so turn them into
        # shares of the parent's parent before adding them up, and back afterwards
        merged = _to_total_ratio(d.get("tasks", {}), d["ratio"])
        for sub_name, sub_entry in _to_total_ratio(entry.get("tasks", {}), entry["ratio"]).items():
            _add_task_ratio(merged, sub_name, sub_entry, True)
        d["tasks"] = _to_relative_ratio(merged, d["ratio"] + entry["ratio"])
    d["ratio"] += entry["ratio"]


def _to_total_ratio(task_dict, parent_ratio):
    result = {}
    for name, entry in task_dict.items():
        ratio = entry["ratio"] * parent_ratio
        result[name] = {"ratio": ratio}
        if "tasks" in entry:
            result[name]["tasks"] = _to_total_ratio(entry["tasks"], ratio)
    return result


def _to_relative_ratio(task_dict, parent_ratio):
    result = {}
    for name, entry in task_dict.items():
        result[name] = {"ratio": entry["ratio"] / parent_ratio}
        if "tasks" in entry:
            result[name]["tasks"] = _to_relative_ratio(entry["tasks"], entry["ratio"])
    return result


def _get_task_name(task) -> str:
    # any callable can be a task, but not all of them have a __name__ (e.g. functools.partial)
    while isinstance(task, partial):
        task = task.func
    return getattr(task, "__name__", type(task).__name__)
