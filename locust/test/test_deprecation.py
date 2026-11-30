from locust import User
from locust.user.task import TaskSet

import warnings


def test_user_with_non_class_task_set_attribute_is_accepted():
    with warnings.catch_warnings(record=True) as caught:
        warnings.simplefilter("always")
        user_class = type("UserWithDisabledTaskSet", (User,), {"task_set": None})

    assert user_class.tasks == []
    assert not [warning for warning in caught if issubclass(warning.category, DeprecationWarning)]


def test_user_with_non_class_task_set_dict_value_is_accepted():
    user_class = type("UserWithDictTaskSet", (User,), {"task_set": {"old": "value"}})

    assert user_class.tasks == []


def test_user_with_task_set_subclass_still_warns():
    class OldTaskSet(TaskSet):
        pass

    with warnings.catch_warnings(record=True) as caught:
        warnings.simplefilter("always")
        type("UserWithOldTaskSet", (User,), {"task_set": OldTaskSet})

    assert [str(warning.message) for warning in caught if issubclass(warning.category, DeprecationWarning)]
