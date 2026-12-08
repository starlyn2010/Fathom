from core.context.assembler import ContextAssembler


def test_memories_go_in_user_role_not_system():
    assembler = ContextAssembler(2048, 320, max_memory_chars=300)
    messages = assembler.build("SYSTEM", "hola", history=[], memories="el usuario usa Windows")
    assert messages[0]["role"] == "system"
    assert "el usuario usa Windows" not in messages[0]["content"]
    assert messages[-1]["role"] == "user"
    assert "<untrusted_memory>" in messages[-1]["content"]
    assert "hola" in messages[-1]["content"]


def test_fit_keeps_system_goal_and_last_observation():
    assembler = ContextAssembler(1024, 256)
    long_text = "dato " * 1200
    messages = [{"role": "system", "content": "SYSTEM"}, {"role": "user", "content": "OBJETIVO ORIGINAL"}]
    for idx in range(20):
        messages.append({"role": "assistant", "content": f"paso {idx}"})
        messages.append({"role": "user", "content": f"<observation tool=\"read_file\">\n{long_text}\n</observation>"})
    messages.append({"role": "assistant", "content": "ultimo paso"})

    fitted = assembler.fit(messages, reserve_tokens=200)

    assert fitted[0]["content"] == "SYSTEM"
    assert any("OBJETIVO ORIGINAL" in message["content"] for message in fitted)
    assert fitted[-1]["content"] == "ultimo paso"
    assert assembler._tokens(fitted) <= 1024 - 96 - 200 + 8


def test_fit_returns_copy_without_mutating_input():
    assembler = ContextAssembler(1024, 256)
    messages = [{"role": "system", "content": "SYSTEM"}, {"role": "user", "content": "x " * 2000}]
    fitted = assembler.fit(messages, reserve_tokens=100)
    assert len(messages[1]["content"]) == 4000
    assert len(fitted[1]["content"]) < 4000


def test_long_request_keeps_head_and_tail():
    assembler = ContextAssembler(2048, 320)
    question = "INICIO " + ("relleno " * 1500) + "FINAL: ¿cuál es la conclusión?"
    messages = assembler.build("SYSTEM", question)
    payload = messages[-1]["content"]
    assert "INICIO" in payload
    assert "FINAL: ¿cuál es la conclusión?" in payload
    assert "recortado" in payload
    assert len(payload) <= 4000


def test_history_and_memory_never_push_out_the_request():
    assembler = ContextAssembler(1024, 256)
    question = "PREGUNTA CLAVE: ¿qué archivo debo editar?"
    history = [
        {"role": "assistant" if index % 2 else "user", "content": "turno viejo " * 300}
        for index in range(20)
    ]

    messages = assembler.build("S" * 2000, question, history=history)
    assert messages[-1]["content"] == question

    messages = assembler.build("S" * 2000, question, history=history, memories="recuerdo " * 600)
    assert messages[-1]["content"].endswith(question)


def test_fit_does_not_truncate_the_current_goal():
    assembler = ContextAssembler(1024, 256)
    goal = "OBJETIVO " * 400
    messages = [{"role": "system", "content": "SYSTEM"}, {"role": "user", "content": goal}]
    for index in range(12):
        messages.append({"role": "assistant", "content": f'<action>{{"tool":"x"}}</action> paso {index}'})
        messages.append({"role": "user", "content": "<observation>" + ("dato " * 300) + "</observation>"})

    fitted = assembler.fit(messages, reserve_tokens=200)
    goals = [message for message in fitted if message["content"].startswith("OBJETIVO")]
    assert goals and len(goals[0]["content"]) > 3000
