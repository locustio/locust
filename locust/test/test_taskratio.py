from locust.dispatch import UsersDispatcher
from locust.runners import WorkerNode
from locust.user import TaskSet, User, task
from locust.user.inspectuser import _calc_distribution, _get_task_ratio, get_ratio

import unittest
from functools import partial


class TestTaskRatio(unittest.TestCase):
    def test_task_ratio_command(self):
        class Tasks(TaskSet):
            @task
            def root_task1(self):
                pass

            @task
            class SubTasks(TaskSet):
                @task
                def task1(self):
                    pass

                @task
                def task2(self):
                    pass

        class MyUser(User):
            tasks = [Tasks]

        ratio_dict = _get_task_ratio(Tasks.tasks, True, 1.0)

        self.assertEqual(
            {
                "SubTasks": {"tasks": {"task1": {"ratio": 0.25}, "task2": {"ratio": 0.25}}, "ratio": 0.5},
                "root_task1": {"ratio": 0.5},
            },
            ratio_dict,
        )

    def test_task_ratio_command_with_locust_weight(self):
        class Tasks(TaskSet):
            @task(1)
            def task1(self):
                pass

            @task(3)
            def task3(self):
                pass

        class UnlikelyUser(User):
            weight = 1
            tasks = [Tasks]

        class MoreLikelyUser(User):
            weight = 3
            tasks = [Tasks]

        ratio_dict = get_ratio([UnlikelyUser, MoreLikelyUser], {"UnlikelyUser": 1, "MoreLikelyUser": 3}, True)

        self.assertDictEqual(
            {
                "UnlikelyUser": {
                    "ratio": 0.25,
                    "tasks": {
                        "Tasks": {
                            "tasks": {
                                "task1": {"ratio": 0.25 * 0.25},
                                "task3": {"ratio": 0.25 * 0.75},
                            },
                            "ratio": 0.25,
                        }
                    },
                },
                "MoreLikelyUser": {
                    "ratio": 0.75,
                    "tasks": {
                        "Tasks": {
                            "tasks": {
                                "task1": {"ratio": 0.75 * 0.25},
                                "task3": {"ratio": 0.75 * 0.75},
                            },
                            "ratio": 0.75,
                        },
                    },
                },
            },
            ratio_dict,
        )
        unlikely = ratio_dict["UnlikelyUser"]["tasks"]["Tasks"]["tasks"]
        likely = ratio_dict["MoreLikelyUser"]["tasks"]["Tasks"]["tasks"]
        assert (
            unlikely["task1"]["ratio"]
            + unlikely["task3"]["ratio"]
            + likely["task1"]["ratio"]
            + likely["task3"]["ratio"]
            == 1
        )

    def test_task_ratio_tasks_without_unique_name(self):
        def visit(user, page):
            pass

        class Visit:
            def __call__(self, user):
                pass

        class MyUser(User):
            tasks = {
                partial(visit, page="home"): 1,
                partial(visit, page="cart"): 1,
                Visit(): 1,
                (lambda user: None): 3,
                (lambda user: None): 2,
            }

        self.assertEqual(
            {
                "visit": {"ratio": 0.25},
                "Visit": {"ratio": 0.125},
                "<lambda>": {"ratio": 0.625},
            },
            _get_task_ratio(MyUser.tasks, True, 1.0),
        )

    def test_task_ratio_task_sets_with_same_name(self):
        def make_task(name):
            def t(user):
                pass

            t.__name__ = name
            return t

        def make_group(*task_names):
            class Group(TaskSet):
                tasks = [make_task(name) for name in task_names]

            return Group

        class MyUser(User):
            tasks = {make_group("a"): 1, make_group("b", "c"): 3}

        self.assertEqual(
            {"Group": {"ratio": 0.5, "tasks": {"a": {"ratio": 0.125}, "b": {"ratio": 0.1875}, "c": {"ratio": 0.1875}}}},
            _get_task_ratio(MyUser.tasks, True, 0.5),
        )
        self.assertEqual(
            {"Group": {"ratio": 1.0, "tasks": {"a": {"ratio": 0.25}, "b": {"ratio": 0.375}, "c": {"ratio": 0.375}}}},
            _get_task_ratio(MyUser.tasks, False, 0.5),
        )

        # a task function with the same name counts towards the ratio, but has no sub-tasks
        func, group_a, group_b = make_task("Group"), make_group("a"), make_group("b")
        for tasks in ([func, func, group_a, group_b], [group_a, group_b, func, func]):
            for total in (True, False):
                with self.subTest(order=[t.__name__ for t in tasks], total=total):
                    self.assertEqual(
                        {"Group": {"ratio": 1.0, "tasks": {"a": {"ratio": 0.25}, "b": {"ratio": 0.25}}}},
                        _get_task_ratio(tasks, total, 1.0),
                    )

    def test_user_distribution_matches_dispatcher(self):
        class A(User):
            pass

        class B(User):
            pass

        class C(User):
            weight = 2

        class D(User):
            fixed_count = 1

        for user_classes in ([A, B], [A, B, C], [A, B, C, D]):
            for num_users in (1, 2, 3, 5, 7, 10):
                dispatcher = UsersDispatcher(worker_nodes=[WorkerNode("w")], user_classes=user_classes)
                dispatcher.new_dispatch(target_user_count=num_users, spawn_rate=num_users)
                spawned = list(dispatcher)[-1]["w"]
                with self.subTest(user_classes=[u.__name__ for u in user_classes], num_users=num_users):
                    self.assertEqual(spawned, _calc_distribution(user_classes, num_users))
