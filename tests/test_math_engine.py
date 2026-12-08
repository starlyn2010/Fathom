from engines.mathematics.math_engine import MathEngine


def test_integer_result_has_no_float_noise():
    result = MathEngine().process("Calcula 120 / 4 + 15")
    assert result["status"] == "success"
    assert result["solution"] == "45"


def test_rational_result_stays_exact():
    result = MathEngine().process("1 / 3 + 1 / 6")
    assert result["status"] == "success"
    assert result["solution"] == "1/2"


def test_irrational_result_is_rounded():
    result = MathEngine().process("sqrt(2)")
    assert result["status"] == "success"
    assert result["solution"].startswith("1.414213562")


def test_rejects_code_execution(monkeypatch, tmp_path):
    monkeypatch.chdir(tmp_path)
    engine = MathEngine()

    first = engine.process("__import__('os').system('echo pwn > pwn.txt')")
    second = engine.process("open('pwn2.txt','w').write('pwn')")

    assert first["status"] == "error"
    assert second["status"] == "error"
    assert not (tmp_path / "pwn.txt").exists()
    assert not (tmp_path / "pwn2.txt").exists()


def test_rejects_computation_bombs():
    engine = MathEngine()

    assert engine.process("factorial(1000000000)")["status"] == "error"
    assert engine.process("9**9**9")["status"] == "error"
    assert engine.process("2**999999")["status"] == "error"


def test_still_solves_simple_equations():
    result = MathEngine().process("x**2 = 4")
    assert result["status"] == "success"
    assert "-2" in result["solution"] and "2" in result["solution"]
