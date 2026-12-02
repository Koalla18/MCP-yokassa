"""Composition Root: wires settings, infrastructure adapters, Agent Engine, and Application Use Cases."""

from collections.abc import Callable
from pathlib import Path

from ..application.agent import AgentBudget, AgentOrchestrator
from ..application.ports import Clock, FixtureSettlementPort, LLMProvider, PaymentGateway
from ..application.use_cases import (
    ApproveRecoveryAction,
    CreateProfile,
    ExecuteRecoveryAction,
    GetBusinessOverview,
    ImportBusinessData,
    InvestigateIncident,
    PollPendingActions,
    RejectRecoveryAction,
    ScanBusinessPayments,
    SettleFixturePayment,
    UpdatePolicy,
    VerifyPayment,
)
from ..infrastructure.clock import SystemClock
from ..infrastructure.config import AppSettings, TestShopSettings
from ..infrastructure.fixture.fixture_gateway import FixturePaymentGateway
from ..infrastructure.fixture.sample_data import dataset
from ..infrastructure.llm.providers import build_llm_provider
from ..infrastructure.persistence.repositories import SqliteUnitOfWorkFactory
from ..infrastructure.persistence.sqlite import migrate_database
from ..infrastructure.yookassa.live_gateway import YooKassaPaymentGateway


class AppContainer:
    """Dependency injection container runnable from HTTP, CLI, or background worker."""

    def __init__(
        self,
        settings: AppSettings,
        *,
        clock: Clock | None = None,
        gateway: PaymentGateway | None = None,
        gateway_factory: Callable[[SqliteUnitOfWorkFactory], PaymentGateway] | None = None,
        llm_provider: LLMProvider | None = None,
        agent_budget: AgentBudget | None = None,
    ):
        self.settings = settings
        self.clock: Clock = clock or SystemClock()
        self.uow_factory = SqliteUnitOfWorkFactory(settings.db_path, clock=self.clock)

        if gateway is not None:
            self.gateway: PaymentGateway = gateway
        elif gateway_factory is not None:
            self.gateway = gateway_factory(self.uow_factory)
        elif settings.test_shop is not None:
            self.gateway = YooKassaPaymentGateway(
                self.uow_factory,
                settings.test_shop,
                clock=self.clock,
            )
        else:
            self.gateway = FixturePaymentGateway(self.uow_factory)

        self.settlement_port: FixtureSettlementPort | None = (
            self.gateway
            if (settings.test_shop is None and isinstance(self.gateway, FixtureSettlementPort))
            else None
        )
        self.llm_provider: LLMProvider | None = (
            llm_provider if llm_provider is not None else build_llm_provider(settings.model)
        )
        self.model_tag: str | None = (
            f"{self.llm_provider.name}/{self.llm_provider.model}/investigator-v1"
            if self.llm_provider is not None
            else None
        )
        self.orchestrator = AgentOrchestrator(budget=agent_budget or AgentBudget())

        # Wire Application Use Cases
        self.verify_payment = VerifyPayment(self.uow_factory, self.gateway, self.clock)
        self.poll_pending = PollPendingActions(self.uow_factory, self.verify_payment, self.clock)
        self.scan_business_payments = ScanBusinessPayments(
            self.uow_factory,
            self.gateway,
            self.poll_pending,
            self.clock,
        )
        self.investigate_incident = InvestigateIncident(
            self.uow_factory,
            self.orchestrator,
            self.clock,
            llm_provider=self.llm_provider,
            model_tag=self.model_tag,
        )
        self.approve_action = ApproveRecoveryAction(
            self.uow_factory,
            self.gateway,
            self.clock,
            model_tag=self.model_tag,
        )
        self.reject_action = RejectRecoveryAction(self.uow_factory)
        self.execute_action = ExecuteRecoveryAction(
            self.uow_factory,
            self.gateway,
            self.verify_payment,
            self.clock,
            model_tag=self.model_tag,
        )
        self.settle_fixture_payment = SettleFixturePayment(self.uow_factory, self.settlement_port)
        self.get_overview = GetBusinessOverview(
            self.uow_factory,
            self.clock,
            base_profiles=settings.profiles,
            monitor_interval_seconds=settings.monitor_interval_seconds,
            llm_provider=self.llm_provider,
            model_tag=self.model_tag,
        )
        self.update_policy = UpdatePolicy(self.uow_factory)
        self.import_business_data = ImportBusinessData(self.uow_factory, self.clock)
        self.create_profile = CreateProfile(
            self.uow_factory,
            self.clock,
            live_mode=settings.test_shop is not None,
        )

    @property
    def mode(self) -> str:
        return "LIVE MCP" if self.settings.test_shop is not None else "FIXTURE"

    def startup(self) -> None:
        seed_fn = (
            (lambda profile: self.settings.test_shop.seed(profile, self.clock.utc_iso()))
            if self.settings.test_shop is not None
            else dataset
        )
        migrate_database(self.settings.db_path, self.settings.profiles, seed_fn, clock=self.clock)

    def health(self) -> dict:
        with self.uow_factory.begin(write=False) as uow:
            version = uow.database_version()
        return {"status": "ok", "database_version": version, "mode": self.mode}

    def config(self) -> dict:
        return {"default_profile": next(iter(self.settings.profiles)), "mode": self.mode}

    @classmethod
    def build(
        cls,
        *,
        db_path: str | Path | None = None,
        test_shop: TestShopSettings | None = None,
        gateway_factory: Callable[[SqliteUnitOfWorkFactory], PaymentGateway] | None = None,
        llm_provider: LLMProvider | None = None,
        monitoring: bool = True,
        clock: Clock | None = None,
        env: dict[str, str] | None = None,
    ) -> "AppContainer":
        settings = AppSettings.from_env(
            db_path=db_path,
            test_shop=test_shop,
            monitoring_enabled=monitoring,
            env=env,
        )
        return cls(
            settings,
            clock=clock,
            gateway_factory=gateway_factory,
            llm_provider=llm_provider,
        )
