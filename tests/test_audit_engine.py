"""统一内容审核引擎单元测试（敏感词 + 用户风控 + 链接/域名，自动优先）。

覆盖：
- 干净文本自动通过（PASS）；
- 高危词自动拒绝（REJECT）；
- 中等词进人工（AUDIT）；
- 用户风控从严：中等词升拒绝、低风险词升人工；
- 链接域名黑名单拒绝 / 白名单放行 / 未知域名进人工（白名单非空时）；
- 词库自带分类命中（levels.json 映射层级）；敏感词打码；reason 脱敏。
"""


import pytest

from app.services.audit.engine import (
    AuditDecision,
    UserRisk,
    audit_text,
)
from app.services.audit.word_filter import WordLevel, word_filter
from app.services.message.insite.notify import NotifyService

# 词库目录 / 分类目录名（与模块常量一致，测试内字符串避免包遮蔽）
_CAT_DIRNAME = "categories"
_LEVELS_FILENAME = "levels.json"


@pytest.fixture(autouse=True)
def _default_words():
    """每个用例前用测试词库（明确可控），结束后恢复文件词库。"""
    word_filter.reload_words(high=["诈骗"], medium=["广告"], low=["口水词"])
    yield
    word_filter.load(force=True)


@pytest.fixture
def words_dir(tmp_path, monkeypatch):
    """把词库目录临时指向 tmp_path，并创建 categories 子目录。"""
    cat = tmp_path / _CAT_DIRNAME
    cat.mkdir()
    monkeypatch.setenv("SENSITIVE_WORDS_DIR", str(tmp_path))
    return tmp_path


def test_clean_text_passes():
    result = audit_text("今天天气真好")
    assert result.passed
    assert result.decision == AuditDecision.PASS
    assert not result.hit_words


def test_empty_text_passes():
    result = audit_text("")
    assert result.passed


def test_high_risk_word_rejected():
    result = audit_text("这是一个诈骗网站")
    assert result.rejected
    assert result.decision == AuditDecision.REJECT
    # 库内命中词存原文（供审核 / 审计）
    assert list(result.hit_words.value_of(WordLevel.HIGH) or ()) == ["诈骗"]
    # 对外 reason 已打码，不含原文
    assert "诈*" in result.reason
    assert "诈骗" not in result.reason


def test_medium_word_needs_manual():
    result = audit_text("欢迎来看我的广告")
    assert result.need_manual
    assert result.decision == AuditDecision.AUDIT
    assert "广告" in (result.hit_words.value_of(WordLevel.MEDIUM) or ())


def test_strict_user_medium_becomes_reject():
    """用户风控从严：中等敏感词升级为自动拒绝（少进人工）。"""
    result = audit_text("欢迎来看我的广告", risk=UserRisk(violation_count=5))
    assert result.rejected
    assert result.risk is not None and result.risk.strict


def test_strict_user_low_word_becomes_manual():
    """用户风控从严：低风险词也进人工。"""
    result = audit_text("口水词", risk=UserRisk(is_banned=True))
    assert result.need_manual


def test_low_word_only_recorded_for_normal_user():
    """普通用户命中低风险词：仅记录，判定仍通过。"""
    result = audit_text("口水词")
    assert result.passed
    assert "口水词" in (result.hit_words.value_of(WordLevel.LOW) or ())


def test_reload_words_takes_effect():
    """热加载后新词立即生效（无需重启）。"""
    word_filter.reload_words(high=["新高危词"])
    result = audit_text("这里有新高危词")
    assert result.rejected
    word_filter.reload_words(high=["诈骗"], medium=["广告"], low=["口水词"])
    assert audit_text("这里有新高危词").passed


# ---------------- 链接 / 域名 ----------------


def test_link_blacklist_rejected(words_dir):
    (words_dir / "domains_blacklist.txt").write_text("spam.example\n", encoding="utf-8")
    result = audit_text("来这里看看 https://spam.example/a")
    assert result.rejected
    assert "spam.example" in result.reason


def test_link_whitelist_pass(words_dir):
    (words_dir / "domains_whitelist.txt").write_text("i0.hdslb.com\n", encoding="utf-8")
    result = audit_text("看图 https://i0.hdslb.com/x.jpg")
    assert result.passed


def test_unknown_domain_needs_manual(words_dir):
    """白名单非空（严格模式）下的未知域名 → 进人工。"""
    (words_dir / "domains_whitelist.txt").write_text("i0.hdslb.com\n", encoding="utf-8")
    result = audit_text("外链 https://some-unknown.site/a")
    assert result.need_manual


def test_disable_link_check(words_dir):
    """关闭链接检查时，黑名域名不触发拒绝（纯文本场景）。"""
    (words_dir / "domains_blacklist.txt").write_text("spam.example\n", encoding="utf-8")
    result = audit_text("来这里看看 https://spam.example/a", check_link=False)
    assert result.passed


# ---------------- 词库自带分类 ----------------


def test_category_high_word_rejected(words_dir):
    """分类词库命中 → 按 levels.json 映射高风险 → 自动拒绝，带命中分类。"""
    (words_dir / _CAT_DIRNAME / "涉政类.txt").write_text(
        "某个涉政演示词\n", encoding="utf-8"
    )
    (words_dir / _LEVELS_FILENAME).write_text('{"涉政类": "high"}', encoding="utf-8")
    word_filter.load(force=True)

    result = audit_text("这条含某个涉政演示词")
    assert result.rejected
    assert list(result.hit_categories.value_of("涉政类") or ()) == ["某个涉政演示词"]
    assert "涉政类" in result.reason

    word_filter.load(force=True)  # 恢复


def test_category_default_medium_needs_manual(words_dir):
    """分类未在 levels.json 里 → 默认 medium → 进人工。"""
    (words_dir / _CAT_DIRNAME / "广告类.txt").write_text("某引流词\n", encoding="utf-8")
    word_filter.load(force=True)

    result = audit_text("这条含某引流词")
    assert result.need_manual
    assert list(result.hit_categories.value_of("广告类") or ()) == ["某引流词"]
    assert "广告类" in result.reason

    word_filter.load(force=True)


# ---------------- 脱敏（打码） ----------------


def test_mask_word():
    from app.services.audit.mask import mask_word

    assert mask_word("诈") == "*"
    assert mask_word("诈骗") == "诈*"
    assert mask_word("赌博平台") == "赌**台"


def test_mask_text():
    from app.services.audit.mask import mask_text

    out = mask_text("欢迎赌博平台广告", ["赌博平台", "广告"])
    assert "赌**台" in out
    assert "广告" not in out  # 命中词均已打码
    # 原文不被修改（脱敏只用于对外展示 / 通知）
    assert "赌博平台" in "欢迎赌博平台广告"


def test_reject_reason_contains_masked_words():
    """审核拒绝的 reason 里敏感词已打码（可安全用于通知 / 界面）。"""
    result = audit_text("这是一个诈骗网站")
    assert result.rejected
    assert "诈*" in result.reason
    assert "诈骗" not in result.reason


# ---------------- 误杀防护（词库切分 / 白名单 / 单字词） ----------------


def test_phrase_with_space_not_split_into_common_fragments(words_dir):
    """回归：带空格的短语（「燃烧弹 制作」）不得切出「制作」等通用碎片词误杀。

    同时保留短语本身与其「去空白紧凑形式」的匹配能力。
    """
    (words_dir / _CAT_DIRNAME / "涉枪涉爆类.txt").write_text(
        "燃烧弹 制作\n", encoding="utf-8"
    )
    (words_dir / _LEVELS_FILENAME).write_text(
        '{"涉枪涉爆类": "high"}', encoding="utf-8"
    )
    word_filter.load(force=True)

    assert audit_text("感谢@某某 制作").passed  # 通用碎片词不再单独命中
    assert audit_text("燃烧弹 制作").rejected  # 完整短语仍命中
    assert audit_text("燃烧弹制作").rejected  # 紧凑写法同样命中

    word_filter.load(force=True)  # 恢复


def test_whitelist_exempts_common_word(words_dir):
    """白名单词只在「整词相等」时豁免，长词仍正常命中。"""
    (words_dir / _CAT_DIRNAME / "涉枪涉爆类.txt").write_text(
        "制作\n炸药配方与制作\n", encoding="utf-8"
    )
    (words_dir / _LEVELS_FILENAME).write_text(
        '{"涉枪涉爆类": "high"}', encoding="utf-8"
    )
    (words_dir / "whitelist.txt").write_text("制作\n", encoding="utf-8")
    word_filter.load(force=True)

    assert audit_text("感谢@某某 制作").passed
    assert audit_text("炸药配方与制作").rejected

    word_filter.load(force=True)


def test_single_char_word_ignored(words_dir):
    """单字词无判别力（「枪」会误杀「水枪大战」），不参与匹配。"""
    (words_dir / _CAT_DIRNAME / "涉枪涉爆类.txt").write_text(
        "枪\n手枪\n", encoding="utf-8"
    )
    (words_dir / _LEVELS_FILENAME).write_text(
        '{"涉枪涉爆类": "high"}', encoding="utf-8"
    )
    word_filter.load(force=True)

    assert audit_text("水枪大战").passed
    assert audit_text("手枪").rejected

    word_filter.load(force=True)


# ---------------- 通知文案脱敏 ----------------


async def test_notice_excerpt_masked(monkeypatch):
    """回归：通知里的原文摘录必须先打码，不得把完整敏感词原样下发给作者。"""
    from app.services.audit.notify import send_audit_notice

    captured: dict[str, object] = {}

    async def _fake_send(**kwargs):  # 替换真实的站内信发送，只断言文案
        captured.update(kwargs)

    monkeypatch.setattr(NotifyService, "send_to_user", _fake_send, raising=True)

    result = audit_text("这是一个诈骗网站")
    assert result.rejected
    assert result.all_hit_words == ["诈骗"]

    await send_audit_notice(
        1, result, subject_label="动态", content_excerpt="这是一个诈骗网站，欢迎来看"
    )

    body = str(captured["content"])
    assert "诈*" in body  # 摘录里的敏感词已打码
    assert "诈骗" not in body  # 不得出现完整敏感词
    assert "这是一个诈*网站" in body


# ---------------------------------------------------------------------------
# C 组：用户风控装配（risk.py）与私信 / 话题的判定映射
# ---------------------------------------------------------------------------


class _FakeResult:
    def __init__(self, rows):
        self._rows = list(rows)

    def all(self):
        return self._rows

    def first(self):
        return self._rows[0] if self._rows else None


class _FakeRiskSession:
    """按调用顺序返回封禁行 / 作者质量行，不依赖真实 DB。"""

    def __init__(self, bans=(), quality=None, ban_first=True):
        self.bans = list(bans)
        self.quality = quality
        self.ban_first = ban_first
        self._calls = 0

    async def exec(self, _stmt):
        self._calls += 1
        if self.ban_first and self._calls == 1:
            return _FakeResult(self.bans)
        if not self.ban_first and self._calls == 2:
            return _FakeResult(self.bans)
        return _FakeResult([self.quality] if self.quality else [])


def _ban(services, *, banned_until=None):
    from app.models.db.ban_tbl import UserBan
    from app.models.enums import BanDurationTypeEnum, BanStatusEnum

    return UserBan(
        mid=430001,
        ban_services=services,
        reason="测试封禁",
        duration_type=BanDurationTypeEnum.PERMANENT,
        banned_until=banned_until,
        operator_mid=1,
        status=BanStatusEnum.ACTIVE,
    )


def _quality(*, violations=0, level=0):
    from app.models.db.moment_tbl import MomentAuthorQuality

    return MomentAuthorQuality(
        mid=430001, violationCount=violations, currentLevel=level
    )


async def test_resolve_user_risk_active_dm_ban():
    from app.services.audit.risk import clear_risk_cache, resolve_user_risk

    clear_risk_cache()
    risk = await resolve_user_risk(
        _FakeRiskSession(bans=[_ban(["dm"])], quality=_quality()), 430001, "dm"
    )
    assert risk.is_banned and risk.strict
    clear_risk_cache()


async def test_resolve_user_risk_expired_ban_ignored():
    from datetime import datetime, timedelta

    from app.services.audit.risk import clear_risk_cache, resolve_user_risk

    clear_risk_cache()
    risk = await resolve_user_risk(
        _FakeRiskSession(
            bans=[_ban(["comment"], banned_until=datetime.now() - timedelta(days=1))],
            quality=_quality(),
        ),
        430001,
        "comment",
    )
    assert not risk.is_banned
    clear_risk_cache()


async def test_resolve_user_risk_violations_and_low_level():
    from app.services.audit.risk import clear_risk_cache, resolve_user_risk

    clear_risk_cache()
    risk = await resolve_user_risk(
        _FakeRiskSession(quality=_quality(violations=3, level=2), ban_first=False),
        430001,
        "profile",
    )
    assert risk.violation_count == 3 and risk.is_low_level and risk.strict
    clear_risk_cache()


async def test_resolve_user_risk_unknown_level_not_strict():
    from app.services.audit.risk import clear_risk_cache, resolve_user_risk

    clear_risk_cache()
    risk = await resolve_user_risk(
        _FakeRiskSession(quality=_quality(violations=1, level=0), ban_first=False),
        430001,
        "topic",
    )
    assert not risk.is_low_level and not risk.strict
    clear_risk_cache()


async def test_resolve_user_risk_cache_and_clear():
    from app.services.audit.risk import clear_risk_cache, resolve_user_risk

    clear_risk_cache()
    session = _FakeRiskSession(bans=[_ban(["dm"])], quality=_quality())
    first = await resolve_user_risk(session, 430001, "dm")
    assert first.is_banned
    # 第二次命中缓存，不再查库
    calls_after_first = session._calls
    cached = await resolve_user_risk(session, 430001, "dm")
    assert cached is first and session._calls == calls_after_first
    clear_risk_cache()
    await resolve_user_risk(session, 430001, "dm")
    assert session._calls > calls_after_first
    clear_risk_cache()


def test_dm_and_topic_decision_mapping_with_risk():
    """私信 / 话题共用同一引擎：高危 REJECT，封禁用户中危也升 REJECT。"""
    high = audit_text("这是一条诈骗私信")
    assert high.rejected

    banned = UserRisk(is_banned=True)
    medium = audit_text("欢迎来看广告", risk=banned)
    assert medium.rejected

    normal = audit_text("欢迎来看广告")
    assert normal.need_manual
