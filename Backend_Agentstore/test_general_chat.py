from agent_runtime_utils import is_general_chat


def test_sinhala_question_is_not_small_talk():
    assert is_general_chat("මගේ ගිවිසුමේ කාලය කීයද?") is False
    assert is_general_chat("මට document එක ගැන කියන්න") is False


def test_sinhala_greetings_are_small_talk():
    assert is_general_chat("ආයුබෝවන්!") is True
    assert is_general_chat("බොහොම ස්තූතියි") is True


def test_english_behaviour_unchanged():
    assert is_general_chat("hello") is True
    assert is_general_chat("Thank you") is True
    assert is_general_chat("what is the refund policy") is False
    assert is_general_chat("") is True
