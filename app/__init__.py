"""
Application factory for CAS — a general-purpose, BIR-compliant
computerized accounting system for Philippine SMEs. Industry-agnostic
and used by multiple companies across different industries: trading,
services, retail, construction, and any other line of business that
needs double-entry books.
"""
import click
from flask import Flask
from flask_sqlalchemy import SQLAlchemy
from flask_login import LoginManager
from flask_migrate import Migrate
from flask_wtf.csrf import CSRFProtect, CSRFError
from flask_caching import Cache
from flask_limiter import Limiter
from flask_limiter.util import get_remote_address
from datetime import datetime
import logging
from logging.handlers import RotatingFileHandler
import os

db = SQLAlchemy()
migrate = Migrate()
login_manager = LoginManager()
csrf = CSRFProtect()
cache = Cache()
# IP-based rate limiter. No default limits — applied opt-in per route
# (e.g. auth endpoints) via @limiter.limit(...). Storage/enabled come from config.
limiter = Limiter(key_func=get_remote_address, default_limits=[])

def create_app(config_name=None):
    """Application factory pattern with secure configuration"""
    app = Flask(__name__)

    # Load configuration from config.py
    from config import get_config
    config_obj = get_config(config_name)
    app.config.from_object(config_obj)

    # Configure logging
    if not app.debug and not app.testing:
        log_fmt = logging.Formatter(
            '%(asctime)s %(levelname)s: %(message)s [in %(pathname)s:%(lineno)d]'
        )
        try:
            log_dir = os.path.join(os.path.dirname(os.path.abspath(__file__)), '..', 'logs')
            os.makedirs(log_dir, exist_ok=True)

            file_handler = RotatingFileHandler(
                os.path.join(log_dir, 'cas_app.log'),
                maxBytes=10485760,
                backupCount=10
            )
            file_handler.setFormatter(log_fmt)
            file_handler.setLevel(logging.INFO)
            app.logger.addHandler(file_handler)

            error_handler = RotatingFileHandler(
                os.path.join(log_dir, 'cas_errors.log'),
                maxBytes=10485760,
                backupCount=10
            )
            error_handler.setFormatter(log_fmt)
            error_handler.setLevel(logging.ERROR)
            app.logger.addHandler(error_handler)
        except (OSError, PermissionError):
            # Log directory not writable (e.g. read-only FS on PythonAnywhere);
            # fall back to stderr — the platform captures it in its own error log.
            stream_handler = logging.StreamHandler()
            stream_handler.setFormatter(log_fmt)
            stream_handler.setLevel(logging.INFO)
            app.logger.addHandler(stream_handler)

        app.logger.setLevel(logging.INFO)
        app.logger.info('CAS application startup')

    # Make datetime available in templates (Philippine Standard Time)
    @app.context_processor
    def inject_now():
        from app.utils import ph_now
        return {'now': ph_now()}

    # Make action items count available in all templates for sidebar badge
    @app.context_processor
    def inject_action_items_count():
        from flask import session
        from flask_login import current_user
        count = 0
        if current_user.is_authenticated:
            from app.dashboard.action_items_service import count_action_items
            count = count_action_items(current_user, session.get('selected_branch_id'))
        return {'action_items_count': count}

    # Make current branch available in all templates
    @app.context_processor
    def inject_current_branch():
        from flask_login import current_user
        from flask import session
        current_branch = None
        multi_branch = False
        accessible_branches = []
        if current_user.is_authenticated:
            branch_id = session.get('selected_branch_id')
            if branch_id:
                from app.branches.models import Branch
                current_branch = db.session.get(Branch, branch_id)
            # Hide branch indicators/labels entirely when the company has a
            # single active branch (nothing to disambiguate).
            try:
                from app.branches.models import Branch
                multi_branch = Branch.query.filter_by(is_active=True).count() > 1
            except Exception:
                multi_branch = False
            # Branches this user may switch to (drives the sidebar quick-switcher).
            try:
                from app.users.utils import get_accessible_branches
                accessible_branches = get_accessible_branches(current_user)
            except Exception:
                accessible_branches = []
        return {'current_branch': current_branch, 'multi_branch': multi_branch,
                'accessible_branches': accessible_branches}

    # Make company name and logo available in all templates (sidebar brand)
    @app.context_processor
    def inject_company_info():
        try:
            from app.settings import AppSettings
            company_name = AppSettings.get_setting('company_name') or 'Company Name'
            company_logo = AppSettings.get_setting('company_logo') or None
        except Exception:
            company_name = 'Company Name'
            company_logo = None
        return {'company_name': company_name, 'company_logo': company_logo}

    # Per-user module access helpers for templates (sidebar gating + the user-edit form)
    from app.users.module_access import (can_access_module, visible_transactions,
                                          visible_modules, MODULE_REGISTRY, module_enabled,
                                          build_sidebar)
    app.jinja_env.globals['can_access_module'] = can_access_module
    app.jinja_env.globals['visible_transactions'] = visible_transactions
    app.jinja_env.globals['visible_modules'] = visible_modules
    app.jinja_env.globals['module_registry'] = MODULE_REGISTRY
    app.jinja_env.globals['module_enabled'] = module_enabled
    app.jinja_env.globals['build_sidebar'] = build_sidebar

    # Pre-printed print pages and the cheque: the custom paper size and whole-page shift (RICL-1/2,
    # app/common/print_paper.py). Each page widens its paper list with pp_paper_ctx, and
    # _pp_paper_extra.html reads the limits from pp_paper.
    from app.common import print_paper as _print_paper
    app.jinja_env.globals['pp_paper_ctx'] = _print_paper.paper_ctx
    app.jinja_env.globals['pp_paper'] = _print_paper

    # Previous / Next on the 15 document modules' record pages (BUG-9, app/common/record_nav.py). A global, not
    # fifteen context additions: templates/_record_nav.html is included by every record page and asks for itself.
    from app.common.record_nav import record_nav as _record_nav
    app.jinja_env.globals['record_nav'] = _record_nav

    # products/_quick_add_modal.html needs the category list to render its select.
    # A global, not seven context additions: the partial is included by AP, SI,
    # CDV, CRV, SO, Quotations and PR, and threading `product_categories` through
    # every one of their view contexts is exactly the kind of drift that leaves
    # one form silently broken. Safe to cache/expose -- ProductCategory.to_dict is
    # column-only and the template reads id/code/name, never a relationship.
    from app.utils.cache_helpers import get_active_product_categories
    app.jinja_env.globals['active_product_categories'] = get_active_product_categories
    # Payment terms read "30 DAYS"; the stored value stays "Net 30" (TERMS-1 A, owner 22 Nov 2026).
    from app.utils.payment_terms import terms_label
    app.jinja_env.filters['terms_label'] = terms_label

    from app.users.utils import role_label
    app.jinja_env.filters['role_label'] = role_label

    # Line-item quantity display: whole number for pieces, else 4 decimals.
    @app.template_filter('qty_fmt')
    def qty_fmt_filter(item, blank=''):
        from app.utils import format_line_qty
        return format_line_qty(item, blank)

    # A bare quantity (e.g. a line's KG quantity) formatted as qty_fmt formats a line's.
    @app.template_filter('qty_num')
    def qty_num_filter(q, blank=''):
        from app.utils import format_qty
        return format_qty(q, blank)

    # Add custom Jinja2 filter for JSON parsing
    @app.template_filter('from_json')
    def from_json_filter(s):
        import json
        try:
            return json.loads(s) if s else {}
        except:
            return {}

    # Add custom Jinja2 filter for per-branch sidebar theming (R-11 #231).
    # base.html renders on every authenticated page, so a malformed
    # theme_color (e.g. written out-of-band, bypassing BranchForm's
    # regex-validated ColorField) must degrade to "no theme" rather than
    # 500 the whole page.
    @app.template_filter('derive_sidebar_theme')
    def derive_sidebar_theme_filter(hex_color):
        from app.utils.color import derive_sidebar_theme
        try:
            return derive_sidebar_theme(hex_color)
        except ValueError:
            return None

    # Light-background chip variant (combined AR aging report branch chips,
    # 2026-08-01) -- same fail-closed contract as derive_sidebar_theme_filter
    # above: a malformed/absent stored theme_color degrades to None so the
    # template falls back to the flat-grey chip instead of a 500.
    @app.template_filter('derive_chip_theme')
    def derive_chip_theme_filter(hex_color):
        from app.utils.color import derive_chip_theme
        try:
            return derive_chip_theme(hex_color)
        except ValueError:
            return None

    # BIR purchase-nature classification label. Distinguishes an
    # unclassified value (None) from an unrecognized/stale token -- a bare
    # dict .get(value, '-') would render both identically and hide the
    # latter, which is a data-integrity signal.
    @app.template_filter('nature_label')
    def nature_label_filter(value):
        from app.vat_categories.models import format_purchase_nature
        return format_purchase_nature(value)

    # BIR sales-nature classification label -- sales-side twin of nature_label
    # above (different vocabulary: regular/zero_export/zero_other/exempt/government).
    @app.template_filter('sales_nature_label')
    def sales_nature_label_filter(value):
        from app.sales_vat_categories.models import format_sales_nature
        return format_sales_nature(value)

    # Initialize extensions
    db.init_app(app)
    csrf.init_app(app)
    limiter.init_app(app)

    # Ensure upload directories exist at startup
    import os as _os
    _os.makedirs(_os.path.join(app.config['UPLOAD_FOLDER'], 'accounts_payable'), exist_ok=True)
    _os.makedirs(_os.path.join(app.config['UPLOAD_FOLDER'], 'company'), exist_ok=True)
    for _doc_type in ('purchase_requests', 'purchase_orders', 'receiving_reports', 'cash_disbursements'):
        _os.makedirs(_os.path.join(app.config['UPLOAD_FOLDER'], _doc_type), exist_ok=True)

    # Initialize caching
    cache.init_app(app, config={
        'CACHE_TYPE': 'SimpleCache',  # In-memory cache
        'CACHE_DEFAULT_TIMEOUT': 3600  # 1 hour default timeout
    })

    login_manager.init_app(app)
    login_manager.login_view = 'users.login'
    login_manager.login_message = 'Please log in to access this page.'
    login_manager.login_message_category = 'info'
    # Remember me slides (RM-1 B). Must be registered AFTER init_app: Flask runs after-request
    # hooks last-registered-first, and this one has to mark the cookie before Flask-Login's
    # own hook writes it. See app/users/remember.py.
    from app.users.remember import slide_remember_cookie
    app.after_request(slide_remember_cookie)

    # User loader for Flask-Login
    @login_manager.user_loader
    def load_user(user_id):
        from app.users.models import User
        return db.session.get(User, int(user_id))

    # Import models for migrations (must be before migrate.init_app)
    from app.accounts.models import Account
    from app.accounts.approval_models import AccountChangeRequest
    from app.opening_balances.approval_models import OpeningBalanceChangeRequest  # noqa: F401
    from app.permission_requests.models import PermissionChangeRequest  # noqa: F401
    from app.users.models import User
    from app.users.approved_emails import ApprovedEmail
    from app.branches.models import Branch
    from app.vendors.models import Vendor
    from app.deposit_slip_forms.models import DepositSlipForm  # noqa: F401  (SLIP-NEW)
    from app.vat_categories.models import VATCategory, VATCategoryChangeRequest
    from app.sales_vat_categories.models import SalesVATCategory, SalesVATCategoryChangeRequest
    from app.withholding_tax.models import WithholdingTax, WithholdingTaxChangeRequest
    from app.customers.models import Customer, CustomerDeliverySite
    from app.audit.models import AuditLog
    from app.notifications.models import Notification
    from app.settings import AppSettings
    from app.sales_invoices.models import SalesInvoice, SalesInvoiceItem, SalesInvoiceAttachment
    from app.accounts_payable.models import AccountsPayable, AccountsPayableItem, AccountsPayableAttachment
    from app.accounts_payable import amendment_models  # noqa: F401
    from app.cash_disbursements.models import CashDisbursementVoucher, CDVApLine, CDVExpenseLine
    from app.cash_receipts.models import CashReceiptVoucher, CRVArLine, CRVRevenueLine
    from app.journal_entries.models import JournalEntry, JournalEntryLine
    from app.errors.models import ErrorLog
    from app.periods.models import AccountingPeriod
    from app.year_end.models import FiscalYearClose
    from app.vat_settlement.models import VatSettlement
    from app.units_of_measure.models import UnitOfMeasure
    from app.amendments.models import DocumentRevision  # noqa: F401
    from app.attachments.models import DocumentAttachment  # noqa: F401
    from app.print_layouts.models import PrintLayout, PrintLayoutDevicePref  # noqa: F401
    from app.product_categories.models import ProductCategory
    from app.products.models import Product
    from app.expense_allocation_rules.models import ExpenseAllocationRule
    from app.sales_orders.models import SalesOrder, SalesOrderItem
    from app.quotations.models import Quotation, QuotationItem
    from app.delivery_receipts.models import DeliveryReceipt, DeliveryReceiptItem
    from app.purchase_orders.models import PurchaseOrder, PurchaseOrderItem
    from app.purchase_orders.amendment_models import PurchaseOrderAmendmentRequest  # noqa: F401
    from app.receiving_reports.models import ReceivingReport, ReceivingReportItem
    from app.purchase_requests.models import PurchaseRequest, PurchaseRequestItem
    from app.purchase_requests.amendment_models import PurchaseRequestAmendmentRequest
    from app.sales_memos.models import SalesMemo, SalesMemoItem
    from app.purchase_memos.models import PurchaseMemo, PurchaseMemoItem  # noqa: F401
    from app.backup.models import BackupRun
    from app.employees.models import Employee  # noqa: F401
    from app.withholding_certificates.models import WithholdingCertificateReceived  # noqa: F401
    from app.payroll.tables_models import (
        SSSContributionTable, SSSContributionRow, PhilHealthRate,
        PagIbigRate, CompensationWHTBracket, StatutoryTableChangeRequest
    )  # noqa: F401
    from app.payroll.models import PayrollRun, PayrollRunLine, EmployeeLoan  # noqa: F401
    from app.fixed_assets.models import AssetCategory, FixedAsset  # noqa: F401
    from app.fixed_asset_depreciation.models import DepreciationRun, DepreciationEntry  # noqa: F401
    from app.fixed_asset_disposal.models import FixedAssetDisposal  # noqa: F401
    from app.bank_accounts.models import BankAccount  # noqa: F401
    from app.bank_transfers.models import BankTransfer  # noqa: F401
    from app.petty_cash.models import PettyCashFund, PettyCashVoucher, PettyCashReplenishment  # noqa: F401
    from app.bank_reconciliation.models import BankReconciliation, ReconciliationItem  # noqa: F401
    from app.budgeting.models import BudgetLine  # noqa: F401
    from app.bug_reports.models import BugReport, BugReportImage  # noqa: F401
    from app.bill_of_materials.models import BillOfMaterial, BillOfMaterialLine  # noqa: F401
    from app.work_centers.models import WorkCenter  # noqa: F401
    from app.manufacturing_departments.models import ManufacturingDepartment  # noqa: F401
    from app.production_runs.models import ProductionRun, ProductionRunMaterial  # noqa: F401
    from app.work_orders.models import WorkOrder, WorkOrderMaterial, WorkOrderOperation, WorkOrderCompletion  # noqa: F401
    from app.stock_adjustments.models import (StockMovement, StockBalance, StockAdjustment,
                                               StockAdjustmentLine, StockCostLayer,
                                               StockLayerConsumption, StockLot,
                                               StockLotConsumption, PhysicalCount,
                                               PhysicalCountLine)  # noqa: F401

    # Register blueprints
    from app.dashboard.views import dashboard_bp
    from app.accounts.views import accounts_bp
    from app.users.views import users_bp
    from app.branches.views import branches_bp
    from app.vendors.views import vendors_bp
    from app.employees.views import employees_bp
    from app.deposit_slip_forms.views import deposit_slip_forms_bp   # SLIP-NEW
    from app.withholding_certificates.views import withholding_certificates_bp
    from app.vat_categories.views import vat_categories_bp
    from app.sales_vat_categories.views import sales_vat_categories_bp
    from app.withholding_tax.views import withholding_tax_bp
    from app.customers.views import customers_bp
    from app.audit.views import audit_bp
    from app.sales_invoices.views import sales_invoices_bp
    from app.accounts_payable.views import accounts_payable_bp
    from app.attachments import attachments_bp
    from app.journal_entries.views import journal_entries_bp
    from app.journals.views import journals_bp
    from app.reports.views import reports_bp
    from app.errors.views import errors_bp
    from app.periods.views import periods_bp
    from app.company_settings.views import company_settings_bp
    from app.cash_disbursements.views import cash_disbursements_bp
    from app.cash_receipts.views import cash_receipts_bp
    from app.year_end.views import year_end_bp
    from app.vat_settlement.views import vat_settlement_bp
    from app.staff_management.views import staff_management_bp
    from app.units_of_measure.views import units_of_measure_bp
    from app.product_categories.views import product_categories_bp
    from app.products.views import products_bp
    from app.stock_adjustments.views import stock_adjustments_bp
    from app.expense_allocation_rules.views import expense_allocation_rules_bp
    from app.sales_orders.views import sales_orders_bp
    from app.delivery_receipts.views import delivery_receipts_bp
    from app.quotations.views import quotations_bp
    from app.purchase_orders.views import purchase_orders_bp
    from app.receiving_reports.views import receiving_reports_bp
    from app.purchase_requests.views import purchase_requests_bp
    from app.sales_memos.views import sales_memos_bp
    from app.purchase_memos.views import purchase_memos_bp
    from app.opening_balances.views import opening_balances_bp
    from app.payroll.views import payroll_bp
    from app.permission_requests.views import permission_requests_bp
    from app.fixed_assets.views import fixed_assets_bp
    from app.fixed_asset_depreciation.views import fixed_asset_depreciation_bp
    from app.fixed_asset_disposal.views import fixed_asset_disposal_bp
    from app.bank_accounts.views import bank_accounts_bp
    from app.bank_transfers.views import bank_transfers_bp
    from app.petty_cash.views import petty_cash_bp
    from app.bank_reconciliation.views import bank_reconciliation_bp
    from app.budgeting.views import budgeting_bp
    from app.bill_of_materials.views import bill_of_materials_bp
    from app.work_centers.views import work_centers_bp
    from app.manufacturing_departments.views import manufacturing_departments_bp
    from app.production_runs.views import production_runs_bp
    from app.work_orders.views import work_orders_bp

    app.register_blueprint(dashboard_bp)
    app.register_blueprint(accounts_bp, url_prefix='/accounts')
    app.register_blueprint(users_bp)
    app.register_blueprint(branches_bp)
    app.register_blueprint(vendors_bp)
    app.register_blueprint(employees_bp)
    app.register_blueprint(deposit_slip_forms_bp)
    app.register_blueprint(withholding_certificates_bp)
    app.register_blueprint(vat_categories_bp, url_prefix='/vat-categories')
    app.register_blueprint(sales_vat_categories_bp, url_prefix='/sales-vat-categories')
    app.register_blueprint(withholding_tax_bp, url_prefix='/withholding-tax')
    app.register_blueprint(customers_bp)
    app.register_blueprint(audit_bp)
    app.register_blueprint(sales_invoices_bp)
    app.register_blueprint(accounts_payable_bp)
    app.register_blueprint(attachments_bp)
    app.register_blueprint(journal_entries_bp)
    app.register_blueprint(journals_bp)
    app.register_blueprint(reports_bp)
    app.register_blueprint(errors_bp)
    app.register_blueprint(periods_bp)
    app.register_blueprint(company_settings_bp, url_prefix='/settings')
    app.register_blueprint(cash_disbursements_bp)
    app.register_blueprint(cash_receipts_bp)
    app.register_blueprint(year_end_bp)
    app.register_blueprint(vat_settlement_bp)
    app.register_blueprint(staff_management_bp)
    app.register_blueprint(units_of_measure_bp)
    app.register_blueprint(product_categories_bp)
    app.register_blueprint(products_bp)
    app.register_blueprint(stock_adjustments_bp)
    app.register_blueprint(expense_allocation_rules_bp)
    app.register_blueprint(sales_orders_bp)
    app.register_blueprint(quotations_bp)
    app.register_blueprint(delivery_receipts_bp)
    app.register_blueprint(purchase_orders_bp)
    app.register_blueprint(receiving_reports_bp)
    app.register_blueprint(purchase_requests_bp)
    app.register_blueprint(sales_memos_bp)
    app.register_blueprint(purchase_memos_bp)
    app.register_blueprint(opening_balances_bp)
    app.register_blueprint(payroll_bp)
    app.register_blueprint(permission_requests_bp)
    app.register_blueprint(fixed_assets_bp)
    app.register_blueprint(fixed_asset_depreciation_bp)
    app.register_blueprint(fixed_asset_disposal_bp)
    app.register_blueprint(bank_accounts_bp)
    app.register_blueprint(bank_transfers_bp)
    app.register_blueprint(petty_cash_bp)
    app.register_blueprint(bank_reconciliation_bp)
    app.register_blueprint(budgeting_bp)
    app.register_blueprint(bill_of_materials_bp)
    app.register_blueprint(work_centers_bp)
    app.register_blueprint(manufacturing_departments_bp)
    app.register_blueprint(production_runs_bp)
    app.register_blueprint(work_orders_bp)

    from app.backup.views import backup_bp
    app.register_blueprint(backup_bp)
    from app.bug_reports.views import bug_reports_bp
    app.register_blueprint(bug_reports_bp)
    from app.backup.cli import (backup_run_cmd, backup_verify_cmd, backup_restore_cmd,
                                backup_mint_token_cmd)
    app.cli.add_command(backup_run_cmd)
    app.cli.add_command(backup_verify_cmd)
    app.cli.add_command(backup_restore_cmd)
    app.cli.add_command(backup_mint_token_cmd)
    from app.integrity.cli import integrity_check_cmd
    app.cli.add_command(integrity_check_cmd)
    from app.users.cli import reset_password_cmd
    app.cli.add_command(reset_password_cmd)
    from app.common.old_cancellations import convert_old_cancellations_cmd
    app.cli.add_command(convert_old_cancellations_cmd)

    migrate.init_app(app, db)

    # Serve favicon at the root so the browser's automatic /favicon.ico
    # request doesn't 404 on every page.
    @app.route('/favicon.ico')
    def favicon():
        from flask import send_from_directory
        return send_from_directory(
            app.static_folder, 'favicon.svg', mimetype='image/svg+xml'
        )

    # Register CLI commands
    @app.cli.command('seed-db')
    def seed_database():
        """Seed database with initial data (admin, branch, chart of accounts, etc.)"""
        from app.seeds.seed_data import seed_all

        print("\n" + "="*60)
        print("DATABASE SEEDING")
        print("="*60)

        results = seed_all(force=False)

        print("\n" + "="*60)
        print("SEEDING SUMMARY")
        print("="*60)
        print(f"Admin User: {'Created' if results['admin_user'] else 'Already exists'}")
        print(f"Main Branch: {'Created' if results['main_branch'] else 'Already exists'}")
        print(f"Chart of Accounts: {'Created' if results['chart_of_accounts'] else 'Already exists'}")
        print(f"VAT Categories: {'Created' if results['vat_categories'] else 'Already exists'}")
        print(f"Withholding Tax Codes: {'Created' if results['withholding_tax_codes'] else 'Already exists'}")
        print(f"App Settings: {'Created' if results['app_settings'] else 'Already exists'}")
        print("="*60)
        print("\nDatabase seeding complete!")
        print("\nYou can now:")
        print("  1. Start the application: python flask_app.py")
        print("  2. Login with username: admin")
        print("  3. Password: the value printed above when the admin was created")
        print("     (set CAS_SEED_ADMIN_PASSWORD before seeding for a stable value).")
        print("="*60 + "\n")

    @app.cli.command('seed-minimal')
    def seed_minimal_database():
        """Seed database with bare-minimum data for demo/testing (admin, branch, 6 accounts, 4 VAT cats, 3 WHT codes)."""
        from app.seeds.seed_data import seed_minimal
        seed_minimal()

    @app.cli.command('seed-firm')
    def seed_firm_database():
        """Seed a clean accounting-firm + software-company instance (FIRM_COA + VAT/EWT)."""
        from app.seeds.seed_data import seed_firm
        seed_firm()

    @app.cli.command('seed-construction')
    def seed_construction_database():
        """Seed a clean construction-contractor instance (CONSTRUCTION_COA + VAT/EWT). Refuses a non-empty COA."""
        from app.seeds.seed_data import seed_construction
        seed_construction()

    @app.cli.command('seed-manufacturing')
    def seed_manufacturing_database():
        """Seed a clean manufacturing-company instance (MANUFACTURING_COA + VAT/EWT incl. V0 zero-rated). Refuses a non-empty COA."""
        from app.seeds.seed_data import seed_manufacturing
        seed_manufacturing()

    @app.cli.command('seed-history')
    def seed_history_command():
        """Reset the DB and seed 2021->present APV + CDV demo history."""
        from app.seeds.history_seed import run_seed_history
        summary = run_seed_history(reset=True)
        print("\n[OK] Historical seed complete:")
        for k in ('apv', 'cdv', 'paid', 'partially_paid', 'outstanding',
                  'draft', 'voided', 'unbalanced'):
            print(f"  {k:>15}: {summary[k]}")
        if summary['unbalanced']:
            print("  [WARN] Some posted JEs are unbalanced — investigate before demo.")

    @app.cli.command('seed-demo')
    def seed_demo_command():
        """Build the Zhiyuan Construction demo dataset into the active DB."""
        from app.seeds.demo_seed import run_seed_demo
        summary = run_seed_demo(reset=False)
        print("\n[OK] Demo seed complete:")
        for k in ('si', 'ap', 'crv', 'cdv', 'jv', 'unbalanced'):
            print(f"  {k:>12}: {summary[k]}")
        if summary['unbalanced']:
            print("  [WARN] Some posted JEs are unbalanced — investigate before demo.")

    @app.cli.command('seed-food-demo')
    def seed_food_demo_command():
        """Build the SavorPack Food Manufacturing demo dataset into the active DB."""
        from app.seeds.food_demo import run_seed_food_demo
        summary = run_seed_food_demo(reset=False)
        print("\n[OK] Food demo seed complete:")
        for k in ('si', 'ap', 'crv', 'cdv', 'jv', 'unbalanced'):
            print(f"  {k:>12}: {summary[k]}")
        if summary['unbalanced']:
            print("  [WARN] Some posted JEs are unbalanced — investigate before demo.")

    @app.cli.command('seed-philgen-demo')
    def seed_philgen_demo_command():
        """Build the Philgen Pacific Food Products (exporter) demo dataset into the active DB."""
        from app.seeds.philgen_demo import run_seed_philgen_demo
        summary = run_seed_philgen_demo(reset=False)
        print("\n[OK] Philgen demo seed complete:")
        for k in ('si', 'si_export', 'si_domestic', 'ap', 'crv', 'cdv', 'jv', 'unbalanced'):
            print(f"  {k:>12}: {summary[k]}")
        if summary['unbalanced']:
            print("  [WARN] Some posted JEs are unbalanced — investigate before demo.")

    @app.cli.command('set-document-number-scope')
    @click.argument('scope')
    def set_document_number_scope_command(scope):
        """Set document numbering to 'company' (one shared series) or 'branch'.

        Deliberately a CLI rather than a Company Settings field: this is a
        once-per-client onboarding decision, and flipping it mid-year is the
        riskiest action in the numbering system. It should not be a dropdown any
        admin can nudge.
        """
        from app.settings import AppSettings
        from app.utils.doc_numbering import SCOPE_KEY, COMPANY, BRANCH

        if scope not in (COMPANY, BRANCH):
            print(f"[ERROR] Unknown scope '{scope}'. Use '{COMPANY}' or '{BRANCH}'.")
            raise SystemExit(1)

        old = AppSettings.get_setting(SCOPE_KEY) or f'{COMPANY} (unset)'
        AppSettings.set_setting(SCOPE_KEY, scope, updated_by='cli')
        print(f"[OK] document_number_scope: {old} -> {scope}")

        if scope == BRANCH:
            from app.purchase_requests.models import PurchaseRequest
            from app.purchase_orders.models import PurchaseOrder
            existing = (db.session.query(PurchaseRequest.id).count()
                        + db.session.query(PurchaseOrder.id).count())
            if existing:
                print("  [WARN] This database already holds numbered documents.")
                print("  Under company scope both branches drew from ONE interleaved")
                print("  series, so their highest numbers are ADJACENT. Each branch's")
                print("  next number is skipped past anything already taken, so nothing")
                print("  collides -- but the two series stay interleaved until you")
                print("  separate them. Give each secondary branch a deliberate start")
                print("  (e.g. type 50001 into its next Purchase Request).")

    # Request/Response logging middleware
    @app.before_request
    def log_request_info():
        """Log incoming requests for audit and debugging."""
        from flask_login import current_user
        from flask import request
        app.logger.info(
            f"{request.method} {request.path}",
            extra={
                'user': current_user.username if current_user.is_authenticated else 'anonymous',
                'ip': request.remote_addr,
                'endpoint': request.endpoint
            }
        )

    @app.after_request
    def log_response_info(response):
        """Log response status for failed requests."""
        from flask import request
        from flask_login import current_user
        if response.status_code >= 400:
            app.logger.warning(
                f"{request.method} {request.path} -> {response.status_code}",
                extra={
                    'user': current_user.username if current_user.is_authenticated else 'anonymous',
                    'ip': request.remote_addr
                }
            )
        return response

    @app.before_request
    def enforce_https():
        """Enforce HTTPS in production environments."""
        from flask import request, redirect, url_for

        # Only enforce HTTPS in production
        if app.config.get('ENV') == 'production' or app.config.get('ENFORCE_HTTPS'):
            # Check if request is not secure (not HTTPS)
            if not request.is_secure and not request.headers.get('X-Forwarded-Proto') == 'https':
                # Redirect HTTP to HTTPS
                url = request.url.replace('http://', 'https://', 1)
                return redirect(url, code=301)

    BRANCH_EXEMPT_ENDPOINTS = {
        'users.login',
        'users.logout',
        'users.register',
        'users.select_branch',
        'static',
        # A forced-password-change admin must reach change-password even before a
        # branch is selected, or the two before_request gates deadlock.
        'users.change_password',
        # A bug report answers in JSON; a redirect to the branch picker would read as "Sent".
        'bug_reports.create',
    }

    # Endpoints a user forced to change the default password may still reach.
    PW_ROTATION_EXEMPT = {
        'users.change_password', 'users.logout', 'users.login', 'static',
        'bug_reports.create',  # JSON only: a redirect would read as "Sent" in the browser
    }

    @app.before_request
    def enforce_password_rotation():
        """Force any user still on the seeded default password to change it.

        Config-gated (ENFORCE_DEFAULT_PW_CHANGE): on in production, off in the plain
        testing config. Runs BEFORE validate_branch_session so a forced user goes
        straight to change-password rather than the branch picker. The check is
        authoritative on each request while the session is still default, so it
        catches sessions alive from before this guard deployed AND self-heals a
        console-side rotation; a session already proven non-default short-circuits.
        """
        from flask import session, redirect, url_for, request, flash
        from flask_login import current_user

        if request.endpoint is None or request.endpoint in PW_ROTATION_EXEMPT:
            return
        if not current_user.is_authenticated:
            return
        # A password someone else set (admin reset, CLI reset) must be changed first. Read from
        # the user row on every request, never from the session, so no cache can skip it; not
        # config-gated, unlike the default-password check below.
        if getattr(current_user, 'must_change_password', False):
            flash('An administrator set your password. Please choose your own to continue.', 'warning')
            return redirect(url_for('users.change_password'))
        if not app.config.get('ENFORCE_DEFAULT_PW_CHANGE'):
            return
        if session.get('pw_is_default') is False:
            return  # proven non-default this session — fast path, no hash
        if current_user.check_password('admin123'):
            session['pw_is_default'] = True
            flash('Your account still uses the default password. Please set a new one to continue.',
                  'warning')
            return redirect(url_for('users.change_password'))
        session['pw_is_default'] = False

    @app.before_request
    def validate_branch_session():
        """Ensure session branch_id is valid on every request; auto-select or redirect if not."""
        from flask import session, redirect, url_for, request
        from flask_login import current_user
        from app.users.utils import get_accessible_branches

        if request.endpoint is None or request.endpoint in BRANCH_EXEMPT_ENDPOINTS:
            return
        if not current_user.is_authenticated:
            return

        branch_id = session.get('selected_branch_id')
        accessible = get_accessible_branches(current_user)

        if branch_id is not None:
            if any(b.id == branch_id for b in accessible):
                return  # valid — continue

            # stale or deactivated — clear it and fall through to auto-select logic
            session.pop('selected_branch_id', None)

        # branch_id missing — auto-select if only one accessible branch
        if len(accessible) == 1:
            session['selected_branch_id'] = accessible[0].id
            return

        return redirect(url_for('users.select_branch', next=request.url))

    @app.before_request
    def enforce_module_access():
        """Block non-admin users from modules they have not been granted (book_permissions). Admin is never gated here.

        Optional modules disabled at the instance level return 404 for ALL roles (including
        admin) so that the route appears to not exist for this deployment package."""
        from flask import redirect, url_for, request, flash, abort
        from flask_login import current_user
        from app.users.module_access import (module_key_for_endpoint, can_access_module,
                                              module_enabled, can_access_billing_support_endpoint)

        if request.endpoint is None or not current_user.is_authenticated:
            return
        key = module_key_for_endpoint(request.endpoint)
        if key:
            if not module_enabled(key):
                abort(404)   # module not part of this instance's package
            if not can_access_module(current_user, key) \
               and not can_access_billing_support_endpoint(current_user, request.endpoint):
                flash('You do not have access to this module.', 'error')
                return redirect(url_for('dashboard.index'))

    @app.after_request
    def add_security_headers(response):
        """Add security headers to all responses"""
        # Prevent clickjacking attacks
        response.headers['X-Frame-Options'] = 'SAMEORIGIN'

        # Prevent MIME type sniffing
        response.headers['X-Content-Type-Options'] = 'nosniff'

        # Enable XSS protection (for older browsers)
        response.headers['X-XSS-Protection'] = '1; mode=block'

        # Referrer policy
        response.headers['Referrer-Policy'] = 'strict-origin-when-cross-origin'

        # HTTP Strict Transport Security (HSTS)
        # Force HTTPS for 1 year (31536000 seconds)
        # includeSubDomains: Apply to all subdomains
        # preload: Allow browser HSTS preload list inclusion
        if app.config.get('ENV') == 'production' or app.config.get('ENFORCE_HTTPS'):
            response.headers['Strict-Transport-Security'] = 'max-age=31536000; includeSubDomains; preload'

        # Content Security Policy (basic - adjust as needed)
        # Allow scripts and styles from self and inline (needed for Flask templates)
        csp = (
            "default-src 'self'; "
            "script-src 'self' 'unsafe-inline' 'unsafe-eval'; "
            "style-src 'self' 'unsafe-inline' https://fonts.googleapis.com; "
            "img-src 'self' data:; "
            "font-src 'self' data: https://fonts.gstatic.com; "
            "connect-src 'self'; "
            "frame-ancestors 'self'"
        )
        # A view that set a STRICTER policy of its own keeps it. The three
        # attachment preview routes (AP, SI, shared) serve user-uploaded
        # images inline under "default-src 'none'; sandbox"; unconditional
        # assignment here silently replaced that with the page policy.
        response.headers.setdefault('Content-Security-Policy', csp)

        # Permissions Policy (formerly Feature-Policy)
        response.headers['Permissions-Policy'] = 'geolocation=(), microphone=(), camera=()'

        return response

    from app.print_layouts.device import attach_device_cookie
    app.after_request(attach_device_cookie)

    # 429 (rate limit) handler — friendly page + audit trail. This is a specific,
    # benign handler and is intentionally kept while the generic error handlers
    # below remain disabled for traceback visibility.
    @app.errorhandler(429)
    def ratelimit_handler(e):
        from flask import render_template, request, flash
        from app.users.forms import LoginForm
        try:
            from app.audit.utils import log_audit
            log_audit(module='auth', action='rate_limited', record_id=None,
                      record_identifier=request.remote_addr,
                      notes=f'Rate limit exceeded on {request.path}: '
                            f'{getattr(e, "description", "")}')
        except Exception:
            pass
        flash('Too many attempts from your network. Please wait a minute and try again.', 'error')
        return render_template('users/login.html', form=LoginForm()), 429

    # CSRF error handler — registered in ALL environments (like the 429 handler
    # above), not just production, so a dead/stale session fails gracefully
    # instead of crashing with an unhandled 500 (BUG-PA-SESSION-UNEXPECTED-LOGOUT).
    @app.errorhandler(CSRFError)
    def csrf_error_handler(e):
        from flask import redirect, url_for, flash, session
        session.clear()
        flash('Your session has expired. Please log in again.', 'info')
        return redirect(url_for('users.login'))

    # Generic error handlers — friendly pages + DB error logging. Registered
    # only when DEBUG is off (production) so development and tests keep raw
    # tracebacks / exception propagation for visibility. The 429 handler above
    # stays active in all environments.
    if not app.debug:
        from flask import render_template, request
        from flask_login import current_user
        from werkzeug.exceptions import HTTPException

        @app.errorhandler(404)
        def not_found_error(error):
            app.logger.warning(f"404 error: {request.url}")
            return render_template('errors/404.html'), 404

        @app.errorhandler(403)
        def forbidden_error(error):
            app.logger.warning(
                f"403 error: {request.url} by user "
                f"{current_user.id if current_user.is_authenticated else 'anonymous'}"
            )
            return render_template('errors/403.html'), 403

        @app.errorhandler(500)
        def internal_error(error):
            app.logger.critical(f"500 error: {request.url}", exc_info=True)
            from app.errors.utils import log_error_to_db
            log_error_to_db(error, severity='CRITICAL')
            db.session.rollback()
            return render_template('errors/500.html'), 500

        @app.errorhandler(HTTPException)
        def http_exception(error):
            # Keep a real HTTP status (405 wrong method, 413 upload too large,
            # 400 bad request, ...) instead of letting the catch-all Exception
            # handler below relabel every one of them as a 500. 404/403/500 have
            # their own code-specific handlers above and are matched first, so
            # they never reach here. A client-side HTTP error is not an app crash,
            # so it is logged at WARNING and NOT written to the CRITICAL error log.
            # (Regression: a GET on the POST-only /attachments/.../upload route,
            # and a file over MAX_CONTENT_LENGTH, both rendered the 500 page.)
            app.logger.warning(f"{error.code} error: {request.url}")
            return error

        @app.errorhandler(Exception)
        def unhandled_exception(error):
            # HTTPExceptions are handled above; this catches genuine crashes only.
            if isinstance(error, HTTPException):
                return error
            app.logger.critical(f"Unhandled exception: {request.url}", exc_info=True)
            from app.errors.utils import log_error_to_db
            log_error_to_db(error, severity='CRITICAL')
            db.session.rollback()
            return render_template('errors/500.html'), 500

    return app
