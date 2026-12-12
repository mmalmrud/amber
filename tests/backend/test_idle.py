from amber.backend.idle import IdleConfig, IdleMachine


class Clock:
    def __init__(self):
        self.t = 1000.0

    def __call__(self):
        return self.t

    def advance(self, minutes):
        self.t += minutes * 60


def make(dim=2, off=10, standby=30):
    c = Clock()
    return IdleMachine(IdleConfig(dim, off, standby), c), c


def test_dim_then_off_then_standby_when_nothing_plays():
    m, c = make()
    c.advance(1.9); assert m.tick() == [] and m.power == "on"
    c.advance(0.2); assert m.tick() == ["dim"] and m.power == "dim"
    c.advance(5);   assert m.tick() == [] and m.power == "dim"
    c.advance(3);   assert m.tick() == ["sleep"] and m.power == "off"        # 10.1 min
    c.advance(19);  assert m.tick() == [] and not m.standby
    c.advance(1);   assert m.tick() == ["standby"] and m.standby and m.power == "off"
    c.advance(100); assert m.tick() == []


def test_playing_only_dims_never_off_never_standby():
    m, c = make()
    m.set_playing(True)
    c.advance(3);   assert m.tick() == ["dim"]
    c.advance(600); assert m.tick() == []
    assert m.power == "dim" and not m.standby


def test_activity_wakes_from_every_state():
    m, c = make()
    c.advance(3); m.tick()
    assert m.activity() == ["undim"] and m.power == "on"
    c.advance(11); m.tick()
    assert m.power == "off"
    assert m.activity() == ["wake"] and m.power == "on"
    c.advance(40); m.tick()
    assert m.standby
    assert m.activity() == ["resume", "wake"] and not m.standby and m.power == "on"
    assert m.activity() == []


def test_activity_restarts_the_timers():
    m, c = make()
    c.advance(1.5); m.activity()
    c.advance(1.5); assert m.tick() == [] and m.power == "on"
    c.advance(1);   assert m.tick() == ["dim"]


def test_playback_start_wakes_screen_and_standby():
    m, c = make()
    c.advance(45); m.tick()
    assert m.standby and m.power == "off"
    assert m.set_playing(True) == ["resume", "wake"]
    assert m.power == "on" and not m.standby
    assert m.set_playing(True) == []


def test_standby_timer_only_counts_while_nothing_plays():
    m, c = make(dim=0, off=0, standby=30)
    m.set_playing(True)
    c.advance(120); assert m.tick() == []
    m.set_playing(False)                         # stopped: counting starts now, not 2 hours ago
    c.advance(29); assert m.tick() == [] and not m.standby
    c.advance(2);  assert m.tick() == ["sleep", "standby"]   # screen was still on


def test_stopping_playback_gives_a_full_off_timer():
    m, c = make()
    m.set_playing(True)
    c.advance(60); m.tick()
    assert m.power == "dim"
    m.set_playing(False)
    c.advance(9);  assert m.tick() == [] and m.power == "dim"
    c.advance(2);  assert m.tick() == ["sleep"]


def test_zero_means_never():
    m, c = make(dim=0, off=0, standby=0)
    c.advance(10000)
    assert m.tick() == [] and m.power == "on" and not m.standby


def test_off_before_dim_skips_dim():
    m, c = make(dim=20, off=5, standby=0)
    c.advance(6)
    assert m.tick() == ["sleep"]


def test_explicit_sleep_and_standby():
    m, _ = make()
    assert m.sleep() == ["sleep"] and m.sleep() == []
    assert m.enter_standby() == ["standby"] and m.standby
    assert m.enter_standby() == []


def test_configure_applies_live():
    m, c = make()
    c.advance(3)
    assert m.configure(IdleConfig(5, 10, 30)) == [] and m.power == "on"
    assert m.configure(IdleConfig(1, 10, 30)) == ["dim"]


def test_activity_while_awake_restarts_dim_and_sleep_timers():
    m, c = make()
    c.advance(1.9); assert m.activity() == []
    c.advance(1.9); assert m.tick() == [] and m.power == "on"       # 3.8 min after start, 1.9 after the touch
    c.advance(0.2); assert m.tick() == ["dim"]
    m.activity()
    c.advance(9.9); m.tick(); assert m.power == "dim"               # the sleep timer restarted at the touch
    c.advance(0.2); assert m.tick() == ["sleep"]


def test_activity_while_dimmed_undims_and_restarts_the_whole_chain():
    m, c = make()
    c.advance(2.1); m.tick(); assert m.power == "dim"
    c.advance(7)                                # 9.1 min: sleep is near
    assert m.activity() == ["undim"] and m.power == "on"
    c.advance(1.9); assert m.tick() == [] and m.power == "on"       # dim timer restarted
    c.advance(0.2); assert m.tick() == ["dim"]
    c.advance(7.7); assert m.tick() == [] and m.power == "dim"      # sleep timer restarted too (not 10 min after the start)
    c.advance(0.6); assert m.tick() == ["sleep"]


def test_activity_while_asleep_wakes_and_restarts_the_chain():
    m, c = make()
    c.advance(10.1); m.tick(); assert m.power == "off"
    assert m.activity() == ["wake"] and m.power == "on"
    c.advance(2.1); assert m.tick() == ["dim"]
    c.advance(7.8); assert m.tick() == [] and m.power == "dim"
    c.advance(0.5); assert m.tick() == ["sleep"]


def test_activity_while_playing_keeps_dimming_on_the_last_touch_only():
    m, c = make()
    m.set_playing(True)
    c.advance(1.5); m.activity()
    c.advance(1.5); assert m.tick() == []                           # 3 min after the start, 1.5 after the touch
    c.advance(0.6); assert m.tick() == ["dim"]
    c.advance(600); assert m.tick() == [] and m.power == "dim" and not m.standby
