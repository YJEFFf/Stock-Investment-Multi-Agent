from datetime import date, datetime
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, model_serializer


class AppAlert(BaseModel):
    """매매 프로세스의 발송함 → 개인용 앱 알림함 계약."""

    id: str = Field(pattern=r"^[0-9a-f]{32}$")
    created_at: datetime
    title: str = Field(max_length=240)
    body: str = Field(max_length=6000)
    kind: Literal["buy", "sell", "analysis", "error", "warning", "summary", "measurement", "info"]


class WebPushKeys(BaseModel):
    p256dh: str = Field(min_length=80, max_length=100)
    auth: str = Field(min_length=20, max_length=30)


class WebPushSubscription(BaseModel):
    endpoint: str = Field(max_length=2048)
    keys: WebPushKeys


class MobileSnapshot(BaseModel):
    """브로커를 호출하지 않고 저장된 관측 기록만으로 구성하는 조회 결과."""

    generated_at: datetime
    account: dict | None
    nav_history: list[dict]
    holdings: list[dict]
    trades: list[dict]
    operation: dict
    monitoring: dict
    measurements: dict
    warnings: list[str] = Field(default_factory=list)


class DataCollectionUnavailable(RuntimeError):
    """분석을 시작할 수 없는 수집 실패. 정상 관망과 구분해 상위 실행기에 전파한다."""


class DataSourceObservation(BaseModel):
    ticker: str
    source: str
    status: Literal["ok", "empty", "failed"]
    count: int | None = None
    latest: str | None = None
    required: bool = True


class DailyRunRecord(BaseModel):
    run_id: str
    day: str
    started_at: datetime
    ended_at: datetime | None = None
    elapsed_seconds: float | None = None
    deadline_margin_seconds: float | None = None
    git_commit: str
    provider: str
    model: str
    cohort: str = "kis_master_naver_json_20261005"
    status: Literal["started", "collecting", "analysis_started", "completed", "degraded", "failed", "skipped"] = "started"
    reason: str | None = None
    analysis_started: bool = False
    universe: int = 0
    candidates: int = 0
    collection_failed: int = 0
    index_unavailable: bool = False
    decisions: int = 0
    hold: int = 0
    buy: int = 0
    degraded_decisions: int = 0
    unavailable_decisions: int = 0
    gate_rejected: dict[str, int] = Field(default_factory=dict)
    pending: int = 0
    provider_attempted: int = 0
    provider_failed: int = 0
    analyst_failed: int = 0
    sources: list[DataSourceObservation] = Field(default_factory=list)


class UnconfirmedOrder(BaseModel):
    ticker: str
    side: Literal["buy", "sell"]
    quantity: int = Field(gt=0)
    created_at: datetime
    fills_before: tuple[int, float, float | None] | tuple[int, float] | None = None
    order_no: str | None = None
    ready_to_commit: bool = False
    expected_position: dict | None = None
    pending_commit: dict | None = None
    accounted_quantity: int = Field(default=0, ge=0)
    accounted_amount: float = Field(default=0, ge=0, allow_inf_nan=False)
    accounted_fee: float | None = Field(default=0, ge=0, allow_inf_nan=False)
    initial_portfolio: dict | None = None
    settlement_context: dict | None = None


class OHLCVBar(BaseModel):
    date: date
    open: float
    high: float
    low: float
    close: float
    volume: int


class MarketContext(BaseModel):
    """수집기(collectors.py)의 출력이자 분석가의 입력 계약.

    분석가는 데이터를 직접 가져오지 않고 이 객체로 주입받는다.
    """

    ticker: str
    as_of: datetime
    bars: list[OHLCVBar]  # 최근 N영업일 일봉, 오래된 순
    indicators: dict[str, float]  # SMA/RSI/거래량비율 등 파생 지표


class NewsItem(BaseModel):
    title: str
    press: str | None
    published_at: datetime | None
    url: str


class NewsContext(BaseModel):
    """뉴스 수집기의 출력이자 뉴스 분석가의 입력 계약.

    company_news가 메인 판단 대상이고, sector_news는 "이 종목이 속한 업종의 시장
    배경" 참고용이다 — 다른 종목과 비교하는 게 아니라 이 종목 하나를 둘러싼 맥락이다.
    """

    ticker: str
    sector: str
    as_of: datetime
    company_news: list[NewsItem]
    sector_news: list[NewsItem]


class DisclosureItem(BaseModel):
    report_name: str
    submitter: str
    received_at: date
    receipt_no: str
    remark: str | None
    url: str
    # Optional only for historical logs created before identity validation.
    corp_code: str | None = None
    stock_code: str | None = None

    @model_serializer(mode="wrap")
    def _preserve_legacy_shape(self, handler):
        data = handler(self)
        for key in ("corp_code", "stock_code"):
            if data.get(key) is None:
                data.pop(key, None)
        return data


class DisclosurePage(BaseModel):
    """Validated DART pagination; never discard completeness metadata in parsing."""

    page_no: int
    page_count: int
    total_count: int
    total_page: int
    items: list[DisclosureItem]


class DisclosureContext(BaseModel):
    """DART 수집기의 출력이자 공시 분석가의 입력 계약."""

    ticker: str
    as_of: datetime
    disclosures: list[DisclosureItem]
    # Receipt dates have day precision; as_of remains the observation cutoff.
    query_begin: date | None = None
    query_end: date | None = None
    latest_received_at: date | None = None

    @model_serializer(mode="wrap")
    def _preserve_legacy_shape(self, handler):
        data = handler(self)
        for key in ("query_begin", "query_end", "latest_received_at"):
            if data.get(key) is None:
                data.pop(key, None)
        return data


class AnalystOpinion(BaseModel):
    agent: str  # "chart" | "news" | "disclosure" | "quant"
    ticker: str
    score: float = Field(ge=-1.0, le=1.0)
    confidence: float = Field(ge=0.0, le=1.0)
    evidence: list[str]  # 원문 ID + 프롬프트 버전 ("prompt:chart@a3f2c1")
    as_of: datetime  # 이 판단이 사용한 데이터의 최신 시점
    # Original analyst output and the exact injected data; optional for old journals.
    # These fields do not change the production score-only judgment prompt.
    reasoning: str | None = None
    source_context: MarketContext | NewsContext | DisclosureContext | None = None


class DebateArgument(BaseModel):
    """강세/약세 토론에서 나온 논거 하나. 종목 비교가 아니라 이 종목 하나에 대한
    찬반 논거를 강제로 둘 다 만들게 한 결과다 (docs/PLAN.md §2 — 동조 편향 방지)."""

    stance: Literal["bull", "bear"]
    ticker: str
    argument: str
    strength: float = Field(ge=0.0, le=1.0)  # 이 논거가 실제로 얼마나 설득력 있는가
    evidence: list[str]  # 프롬프트 버전 추적 (AnalystOpinion과 동일한 관례)


class FillRecord(BaseModel):
    """브로커에 실제로 체결된 내역. 매매일지에 적히는 사실은 이것이지 판단 시점
    호가가 아니다 (사용자 확정, 2026-08-15).

    시장가로 주문하므로 판단 시점 호가와 실제 체결가는 항상 다를 수 있다. 실제로
    192820이 호가 210,000에 주문돼 232,000에 체결됐고, 일지가 호가를 적는 바람에
    실제 +6.6% 지점에서 익절이 +20%로 오판돼 발동했다(docs/PLAN.md).

    `price`를 따로 두지 않고 amount/quantity로 계산하는 이유: 부분 체결이 여러 번
    나뉘어도 가중평균이 자동으로 맞기 때문이다.
    """

    quantity: int = Field(gt=0)
    amount: float = Field(gt=0, allow_inf_nan=False)  # 실제 체결 총액(원)
    complete: bool = True  # 주문 수량만큼 다 잡혔는가. False면 체결이 더 있었는데
    # 조회가 못 따라잡은 것이라 quantity·amount가 실제보다 **작다** (kis.fill_after_order).
    # 이 값으로 판단하는 쪽은 수량을 상태 차이에서 다시 뽑아야 한다.
    fee: float | None = Field(default=None, ge=0, allow_inf_nan=False)
    order_total_fee: float | None = Field(default=None, ge=0, allow_inf_nan=False)
    # 이 주문의 위탁수수료(원). 브로커가 주는 값이라 조회 실패나
    # 옛 경로에서는 None으로 남는다 — 0.0으로 채우면 "수수료가 없었다"와 "모른다"가
    # 같은 모양이 된다(AnalystOpinion=None과 같은 패턴). 거래세는 여기 안 들어간다:
    # 브로커 응답의 추정제비용(prsm_tlex_smtl)은 매수·매도 양쪽 같은 요율이라
    # 수수료만 담고 있다(2026-09-01 15건 실측). 세금은 kis.SELL_TAX_RATE로 계산한다.

    @property
    def price(self) -> float:
        return self.amount / self.quantity


class ExitPlan(BaseModel):
    """이 포지션의 손절/익절 규칙. 진입 시점에 한 번 정해지고 청산까지 얼어붙는다
    (사용자 확정, 2026-08-15).

    왜 얼리는가: 보유 중에 LLM에게 손절선을 다시 물으면, 이미 -8%인 포지션 앞에서
    묻게 된다. 그러면 "지지선이 조금 아래라 여유를 둘 필요" 같은 논거가 반드시
    나온다 — 모델이 나빠서가 아니라 물어보면 답을 만들어내기 때문이고, 재시도가
    문턱을 대신 낮췄던 실패(AGENTS.md 서두)와 정확히 같은 모양이다. 아직 이해관계가
    없는 진입 시점에 규칙을 정하게 하고, 그 뒤로는 코드가 그대로 집행한다.

    범위(schemas의 Field 제약)는 정책이 아니라 파싱 사고 방지용 절대 바운드다 —
    LLM이 이 밖의 값을 내면 judgment 단에서 잘라낸다.
    """

    stop_loss_pct: float = Field(ge=-0.15, le=-0.03)  # 진입가 대비, 음수. 도달 시 전량 매도
    take_profit_pct: float = Field(ge=0.06, le=0.30)  # 진입가 대비, 양수. 항상 2 x |stop_loss_pct|
    # (2:1 고정 — LLM은 손절폭 한 숫자만 내고 익절선은 코드가 계산한다. 사용자 확정)
    take_profit_fraction: float = Field(gt=0.0, lt=1.0)  # 트리거마다 "현재" 잔량 대비 매도 비율.
    # 1.0 미만이라 (1-f)^n으로 항상 일부가 남는다 — 익절만으로는 전량 청산되지 않는다.
    trail_pct: float = Field(ge=-0.12, le=-0.03)  # 첫 익절 이후 고점 대비, 음수


class Decision(BaseModel):
    ticker: str
    action: Literal["BUY", "HOLD"]  # 매도는 별도 경로
    reason: str
    inputs: list[AnalystOpinion]  # 이 결정을 만든 의견 전체
    degraded: bool  # 분석가 일부가 실패한 상태에서 나온 결정인가
    debate: list[DebateArgument] = Field(default_factory=list)  # 감사 추적용 강세/약세 논거
    evidence: list[str] = Field(default_factory=list)  # 이 결정 자체를 만든 프롬프트 버전 (매니저)
    exit_plan: ExitPlan | None = None  # 매수 시 이 포지션에 박을 출구 규칙. None이면
    # sell.DEFAULT_EXIT_PLAN(고정 -10%/+20%/1-3/-7%)로 떨어진다 — degraded 판단이거나
    # LLM 응답이 깨졌을 때의 안전한 기본값.


class GateResult(BaseModel):
    approved: bool
    rejected_by: str | None  # "position_limit" | "total_exposure" | ...


class RiskGateConfig(BaseModel):
    """docs/PLAN.md §5에서 확정한 리스크 게이트 수치 (2026-08-08).

    폐기된 룰 두 개는 필드 자체를 지웠다 — 값만 남겨두면 게이트가 실제보다 촘촘한
    것처럼 보인다(pipeline.check_gate docstring에 각각의 이유):
    `daily_loss_limit`(2026-08-20), `sector_concentration_limit`(2026-09-01).
    """

    position_limit: float = 0.15  # 종목당 최대 비중
    total_exposure_limit: float = 1.0  # 총 노출 한도 (현재는 개별 한도로만 통제)


class Position(BaseModel):
    ticker: str
    sector: str
    weight: float  # 포트폴리오 대비 비중
    entry_day: date | None = None  # 최초 진입일(추가매수해도 갱신 안 함) — 매매일지 보유기간 계산용
    entry_price: float | None = None  # 진입 시 가중평균 단가. 매도 로직(src/sell.py)의
    # 손절/익절 판단 전제조건 — 매수 실행 경로가 아직 진입가를 채우지 않는 포지션은
    # None으로 남는다(알려진 갭, docs/PLAN.md §5). None인 포지션은 결정론적 매도
    # 평가가 "판단 불가"로 건너뛴다(AnalystOpinion=None과 같은 패턴).
    peak_price: float | None = None  # 진입(또는 마지막 부분 익절) 이후 관측된 최고가 —
    # 트레일링 익절의 기준점.
    peak_reset_day: date | None = None  # 트레일링 익절로 peak_price를 리셋한 날.
    # 리셋은 "다음 구간을 새 고점부터 추적한다"는 뜻인데, update_peak_price가 매분
    # max(peak, day_high)를 잡고 **day_high >= 현재가는 항상 참**이라 리셋이 다음
    # 회차에 반드시 되돌아왔다(2026-09-02 발견, 2026-08-27 d6c5864의 부작용).
    # 그날의 고가는 리셋 이전 구간을 포함하므로 리셋한 날엔 day_high를 안 본다 —
    # 진입 당일에 day_high를 빼는 것과 정확히 같은 이유다(sell.update_peak_price).
    take_profit_stage: int = 0  # 부분 익절이 몇 번 실행됐는지
    exit_plan: ExitPlan | None = None  # 진입 시 확정된 손절/익절 규칙. 보유 중에는 절대
    # 갱신하지 않는다(ExitPlan docstring 참고). None인 포지션(이 기능 이전에 열렸거나
    # 시뮬레이션 경로로 열린 것)은 sell.DEFAULT_EXIT_PLAN을 그대로 쓴다.
    quantity: int | None = None  # 실제 보유 주수. pipeline.execute_buy_order가 실제
    # KIS 주문을 넣을 때만 채운다 — 브로커에 실주문을 낸 적 없는(순수 시뮬레이션
    # execute()로 연 포지션은 None으로 남는다. 실제 매도 주문 수량 계산에 쓴다
    # (weight는 비중일 뿐 절대 주수를 모른다).


class SellAction(BaseModel):
    """매도는 Decision과 별도 경로다(Decision.action 주석 참고). 결정론적으로 나온
    매도(손절/트레일링 익절)와 LLM 재량 매도(llm_discretionary — 보유 종목 재평가
    결과) 모두 리스크 게이트를 거치지 않는다 — 보유분을 줄이는 행위 자체가 위험을
    낮추는 방향이라 "한도 초과"라는 개념이 성립하지 않는다."""

    ticker: str
    reason: Literal["stop_loss", "take_profit_trail", "llm_discretionary"]
    sell_fraction: float = Field(gt=0.0, le=1.0)  # 이 포지션의 현재 weight 대비 매도 비율
    reasoning: str | None = None  # llm_discretionary일 때만 채워지는 LLM 판단 사유. 결정론적
    # 매도(stop_loss/take_profit_trail)는 룰이 근거 그 자체라 별도 서술이 필요 없다.


class PortfolioState(BaseModel):
    positions: list[Position] = Field(default_factory=list)
    cash_weight: float = 1.0


class MobileAccountObservation(BaseModel):
    """수동 잔고 조회 전용. 일별 NAV·매매 장부에 합치지 않는다."""

    observed_at: datetime
    day: date
    status: Literal["ok"] = "ok"
    total: float = Field(allow_inf_nan=False)
    cash: float = Field(allow_inf_nan=False)
    securities: float = Field(ge=0, allow_inf_nan=False)
    holdings: list[dict]


class ExitOnlyQuote(BaseModel):
    model_config = ConfigDict(extra="forbid")
    price: float = Field(gt=0, allow_inf_nan=False)
    observed_at: datetime
    source: Literal["kis", "naver", "transition_snapshot"]
    provider_at: datetime | None = None
    range_source: Literal["daily", "minute", "snapshot", "unknown"] = "unknown"


class ExitOnlySale(BaseModel):
    model_config = ConfigDict(extra="forbid")
    id: str
    at: datetime
    ticker: str
    # manual_close: 사용자 결정으로 남은 수량을 확인된 종가에 일괄 기록(scripts/close_exit_only_manual.py).
    reason: Literal["stop_loss", "take_profit_first", "take_profit_trail", "manual_close"]
    shares_before: int = Field(gt=0)
    shares_sold: int = Field(gt=0)
    shares_after: int = Field(ge=0)
    entry_price: float = Field(gt=0, allow_inf_nan=False)
    exit_price: float = Field(gt=0, allow_inf_nan=False)
    sell_amount: float = Field(gt=0, allow_inf_nan=False)
    fee_amount: float = Field(ge=0, allow_inf_nan=False)
    tax_amount: float = Field(ge=0, allow_inf_nan=False)
    net_pnl_amount: float = Field(allow_inf_nan=False)
    from_day_range: bool
    quote_source: Literal["kis", "naver"]
    quote_range_source: Literal["daily", "minute", "snapshot", "unknown"] = "unknown"
    quote_provider_at: datetime | None = None


class ExitOnlyState(BaseModel):
    """One atomic ledger: positions, cash, hypothetical sales and notification outbox."""
    model_config = ConfigDict(extra="forbid")
    version: Literal[1] = 1
    session_id: str
    started_at: datetime
    updated_at: datetime
    source_portfolio_sha256: str
    source_portfolio: PortfolioState
    portfolio: PortfolioState
    names: dict[str, str]
    cash: float = Field(ge=0, allow_inf_nan=False)  # includes unsettled cash at transition
    initial_cash: float = Field(ge=0, allow_inf_nan=False)
    initial_total: float = Field(gt=0, allow_inf_nan=False)
    fee_rate: float = Field(ge=0, allow_inf_nan=False)
    tax_rate: float = Field(ge=0, allow_inf_nan=False)
    quotes: dict[str, ExitOnlyQuote]
    share_basis: dict[str, dict] = Field(default_factory=dict)
    basis_warnings: list[str] = Field(default_factory=list)
    sales: list[ExitOnlySale] = Field(default_factory=list)
    outbox: list[AppAlert] = Field(default_factory=list)
    nav_history: list[dict] = Field(default_factory=list)
    last_checked_at: datetime | None = None
    missing_quotes: list[str] = Field(default_factory=list)
    completed_at: datetime | None = None


class ThesisDocument(BaseModel):
    """A preserved input, never an instruction and never a model-written source."""

    source_id: str
    ticker: str
    kind: Literal["chart", "news", "disclosure"]
    scope: Literal["market_data", "headline", "full_text"]
    content: str
    observed_at: datetime
    published_at: datetime | None = None
    published_on: date | None = None


class ThesisCitation(BaseModel):
    model_config = ConfigDict(extra="forbid")
    source_id: str
    quote: str


class ThesisClaim(BaseModel):
    model_config = ConfigDict(extra="forbid")
    statement: str
    invalidation_condition: str
    reasoning_quote: str
    citations: list[ThesisCitation]


class EntryThesisResponse(BaseModel):
    model_config = ConfigDict(extra="forbid")
    status: Literal["documented", "unavailable"]
    explanation: str
    claims: list[ThesisClaim]


class HoldingThesisCheck(BaseModel):
    model_config = ConfigDict(extra="forbid")
    condition_index: int
    status: Literal["intact", "invalidated", "unavailable"]
    reasoning: str
    citations: list[ThesisCitation]


class HoldingThesisResponse(BaseModel):
    model_config = ConfigDict(extra="forbid")
    checks: list[HoldingThesisCheck]


class EntryThesisRecord(BaseModel):
    """Frozen before entry. A started/failed attempt is never generated again."""

    shadow_only: Literal[True] = True
    day: date
    ticker: str
    started_at: datetime
    completed_at: datetime | None = None
    status: Literal["started", "documented", "unavailable"] = "started"
    reason: str = "analysis_in_progress"
    decision: Decision
    decision_hash: str
    prompt_version: str
    model: str
    git_commit: str = "unknown"
    documents: list[ThesisDocument] = Field(default_factory=list)
    claims: list[ThesisClaim] = Field(default_factory=list)


class HoldingThesisRecord(BaseModel):
    """Observation only: deliberately has neither action nor sell_fraction."""

    shadow_only: Literal[True] = True
    day: date
    ticker: str
    started_at: datetime
    completed_at: datetime | None = None
    status: Literal["started", "intact", "invalidated", "unavailable", "no_new_evidence"] = "started"
    reason: str = "analysis_in_progress"
    position: Position
    thesis_hash: str | None = None
    prompt_version: str
    model: str
    git_commit: str = "unknown"
    documents: list[ThesisDocument] = Field(default_factory=list)
    source_failures: list[str] = Field(default_factory=list)
    unconfirmed_order: bool = False
    checks: list[HoldingThesisCheck] = Field(default_factory=list)
    hypothetical_sell_fee_rate: float = Field(ge=0, lt=1, allow_inf_nan=False)
    hypothetical_sell_tax_rate: float = Field(ge=0, lt=1, allow_inf_nan=False)
