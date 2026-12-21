from core.chat.flirt import PIC_ASK


def test_pic_ask_recognises_waiting_and_where_is_my_photo():
    for t in ("Пока жду твое фото", "Где мое фото где ты раком?", "Сучка где фото", "А я жду фото малыш",
              "хочу фотку", "кинь фото", "покажи себя"):
        assert PIC_ASK.search(t), t
    for t in ("я жду тебя", "где ты", "фотография старая висит на стене", "хочу спать"):
        assert not PIC_ASK.search(t), t
