from harness import Writer


def test_smoke(env_a, rec):
    t = env_a.new_tenant()
    tl = env_a.new_timeline(t)
    c = env_a.compute("smoke", t, tl).start()
    w = Writer(c).setup().start()
    import time

    time.sleep(3)
    w.stop()
    rec["writer"] = w.stats()
    rec["timeline_id"] = c.sql("select current_setting('neon.timeline_id')")[0][0]
    assert rec["timeline_id"] == tl
