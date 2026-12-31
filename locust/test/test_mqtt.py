import pytest

pytest.importorskip("gevent")
mqtt = pytest.importorskip("paho.mqtt.client")

from locust.contrib.mqtt import MqttClient
from locust.env import Environment


@pytest.mark.parametrize(
    ("subscription", "expected_name"),
    [
        (("sensors/temp", 1), "subscribe:1:sensors/temp"),
        ([("sensors/temp", 1)], "subscribe:1:sensors/temp"),
    ],
)
def test_subscribe_uses_topic_and_qos_from_subscription(monkeypatch, subscription, expected_name):
    environment = Environment()
    events = []
    environment.events.request.add_listener(lambda **kwargs: events.append(kwargs))

    monkeypatch.setattr(mqtt.Client, "subscribe", lambda *args, **kwargs: (mqtt.MQTT_ERR_SUCCESS, None))

    client = MqttClient(environment=environment)
    result, mid = client.subscribe(subscription)

    assert (result, mid) == (mqtt.MQTT_ERR_SUCCESS, None)
    assert events[0]["name"] == expected_name
    assert events[0]["context"]["qos"] == 1
    assert events[0]["context"]["topic"] == "sensors/temp"

