# Copyright (c) 2024, POS Next and contributors
# For license information, please see license.txt

"""
Bootstrap API - POS Application Startup Data

This module provides a single API endpoint that fetches all data needed
to initialize the POS application. Instead of making 5+ sequential API calls,
the frontend fetches everything in one request.

Data Returned:
    - can_switch_to_desk: True if user has role "Nexus POS Manager" (desk link in POS)
    - locale: User's language preference (e.g., "en", "ar")
    - precision: Number formatting settings from System Settings
        - currency: Decimal places for totals (default: 2)
        - float: Decimal places for rates/quantities (default: 3)
        - rounding_method: "Banker's Rounding" or "Commercial Rounding"
        - number_format: Pattern like "#,###.##"
    - shift: Current open POS Opening Shift (if any)
    - pos_profile: POS Profile configuration
    - pos_settings: POS-specific settings
    - payment_methods: Available payment methods

Performance: ~300-500ms faster than multiple API calls
"""

import time

import frappe
from frappe import _
from frappe.query_builder import DocType
from frappe.query_builder.functions import Coalesce
from frappe.utils import cint, get_fullname, get_system_timezone, now_datetime

from pos_next.api.constants import DEFAULT_POS_SETTINGS, POS_SETTINGS_FIELDS


def get_server_clock_metadata():
	"""Return official server time, timezone, and session user full name."""
	user = frappe.session.user
	return {
		"user_full_name": get_fullname(user) or user,
		"system_time_zone": get_system_timezone() or "America/La_Paz",
		"server_epoch_ms": int(time.time() * 1000),
		"server_now": str(now_datetime()),
	}


@frappe.whitelist()
def get_initial_data():
	"""
	Fetch all initial data needed for POS application startup.

	This is the main bootstrap endpoint called when the POS app loads.
	It combines multiple data sources into a single response.

	Returns:
		dict: {
			success: bool,
			site_name: str,
			locale: str,
			precision: dict,
			can_switch_to_desk: bool,
			shift: dict | None,
			pos_profile: dict | None,
			pos_settings: dict | None,
			payment_methods: list
		}

	Raises:
		AuthenticationError: If user is not logged in (Guest)
	"""
	if frappe.session.user == "Guest":
		frappe.throw(_("Authentication required"), frappe.AuthenticationError)

	accessible_profiles_count = cint(
		frappe.db.sql(
			"""
			SELECT COUNT(DISTINCT p.name)
			FROM `tabPOS Profile` p
			INNER JOIN `tabPOS Profile User` u ON u.parent = p.name
			WHERE p.disabled = 0 AND u.user = %s
			""",
			(frappe.session.user,),
		)[0][0]
	)

	user_roles = frappe.get_roles()

	result = {
		"success": True,
		"user": frappe.session.user,
		**get_server_clock_metadata(),
		"roles": user_roles,
		"installed_apps": frappe.get_installed_apps(),
		"site_name": frappe.local.site,
		"locale": _get_user_language(),
		"precision": _get_precision_settings(),
		"can_switch_to_desk": "Nexus POS Manager" in user_roles,
		"can_checkout": any(
			role in user_roles
			for role in ["POSNext Cashier", "System Manager", "Administrator", "Nexus POS Manager"]
		),
		"can_cancel_invoice": bool(
			frappe.has_permission("Sales Invoice", "cancel") or "Nexus POS Manager" in user_roles
		),
		"accessible_profiles_count": accessible_profiles_count,
		"shift": None,
		"shift_payload": None,
		"pos_profile": None,
		"pos_settings": None,
		"payment_methods": [],
	}

	# Get open shift - if no shift, return early with defaults
	shift = _get_open_shift()
	if not shift:
		return result

	pos_profile = shift["pos_profile_doc"]
	pos_profile_name = pos_profile.name

	result["shift"] = {
		"name": shift["name"],
		"pos_profile": pos_profile_name,
		"period_start_date": str(shift["period_start_date"]),
		"status": shift["status"],
	}

	result["shift_payload"] = {
		"pos_opening_shift": shift["shift_doc"].as_dict(),
		"pos_profile": pos_profile.as_dict(),
		"company": frappe.get_cached_doc("Company", pos_profile.company).as_dict(),
		"server_now": str(frappe.utils.get_datetime()),
	}

	result["pos_profile"] = {
		"name": pos_profile.name,
		"company": pos_profile.company,
		"currency": pos_profile.currency,
		"warehouse": pos_profile.warehouse,
		"selling_price_list": pos_profile.selling_price_list,
		"customer": pos_profile.customer,
		"write_off_account": pos_profile.write_off_account,
		"write_off_cost_center": pos_profile.write_off_cost_center,
		"write_off_limit": pos_profile.write_off_limit or 0,
		"print_format": pos_profile.get("print_format"),
		"auto_print": pos_profile.get("print_receipt_on_order_complete", 0),
		"country": pos_profile.get("country"),
		"ignore_pricing_rule": pos_profile.ignore_pricing_rule or 0,
	}

	result["pos_settings"] = _get_pos_settings(pos_profile)
	result["payment_methods"] = _get_payment_methods(pos_profile_name)
	try:
		from pos_next.api.items import get_item_groups

		result["item_groups_hierarchy"] = get_item_groups(pos_profile_name) or []
	except Exception:
		result["item_groups_hierarchy"] = []

	return result


# =============================================================================
# Private Helper Functions
# =============================================================================


def _get_user_language():
	"""
	Get user's language preference from User doctype.

	Returns:
		str: Language code in lowercase (e.g., "en", "ar", "de")
	"""
	lang = frappe.db.get_value("User", frappe.session.user, "language")
	return (lang or "en").lower()


def _get_precision_settings():
	"""
	Get precision and formatting settings from System Settings.

	Fetches all settings in a single query for performance.
	These settings ensure frontend calculations match ERPNext exactly.

	Returns:
		dict: {
			currency: int - Decimal places for currency totals (default: 2)
			float: int - Decimal places for rates/quantities (default: 3)
			rounding_method: str - "Banker's Rounding" or "Commercial Rounding"
			number_format: str - Number format pattern (e.g., "#,###.##")
		}
	"""
	settings = frappe.db.get_value(
		"System Settings",
		"System Settings",
		["currency_precision", "float_precision", "rounding_method", "number_format"],
		as_dict=True,
	)

	return {
		"currency": int(settings.currency_precision) if settings.currency_precision else 2,
		"float": int(settings.float_precision) if settings.float_precision else 3,
		"rounding_method": settings.rounding_method,
		"number_format": settings.number_format,
	}


def _get_open_shift():
	"""
	Get user's currently active open POS shift (own or shared register shift).
	"""
	from pos_next.api.shifts import ensure_auto_open_shift_for_user, find_active_open_shift_for_user

	shift = find_active_open_shift_for_user(frappe.session.user)

	if not shift:
		auto_shift = ensure_auto_open_shift_for_user(frappe.session.user)
		if not auto_shift:
			return None
		shift = {
			"name": auto_shift.name,
			"pos_profile": auto_shift.pos_profile,
			"period_start_date": auto_shift.period_start_date,
			"status": auto_shift.status,
			"shift_doc": auto_shift,
			"pos_profile_doc": frappe.get_cached_doc("POS Profile", auto_shift.pos_profile),
		}
		return shift

	# Fetch POS Opening Shift & POS Profile once, reuse throughout bootstrap
	shift["shift_doc"] = frappe.get_doc("POS Opening Shift", shift["name"])
	shift["pos_profile_doc"] = frappe.get_cached_doc("POS Profile", shift["pos_profile"])
	return shift


def _get_pos_settings(pos_profile_doc):
	"""
	Get POS Settings for the given POS Profile.

	Some settings are derived from POS Profile (single source of truth):
	- allow_write_off_change: Based on write_off_account and write_off_limit
	- disable_rounded_total: Directly from POS Profile

	Args:
		pos_profile_doc: POS Profile document object

	Returns:
		dict: POS Settings with derived values
	"""
	try:
		from pos_next.api.constants import attach_resolved_print_formats, get_safe_pos_settings_dict

		settings = get_safe_pos_settings_dict(pos_profile_doc.name, require_enabled=True)

		# Derive from POS Profile (single source of truth)
		settings["allow_write_off_change"] = (
			1 if (pos_profile_doc.write_off_account and (pos_profile_doc.write_off_limit or 0) > 0) else 0
		)
		settings["disable_rounded_total"] = pos_profile_doc.disable_rounded_total or 0
		attach_resolved_print_formats(settings, pos_profile=pos_profile_doc.name)
		settings["user_can_manage_stock"] = cint(
			bool(
				frappe.has_permission("Stock Entry", "create")
				or frappe.has_permission("Stock Entry", "write")
				or any(
					r in frappe.get_roles()
					for r in ("Stock User", "Stock Manager", "Sales Manager", "Nexus POS Manager", "System Manager")
				)
			)
		)
		settings["user_can_manage_items"] = cint(
			bool(
				frappe.has_permission("Item", "create")
				or frappe.has_permission("Item", "write")
				or any(
					r in frappe.get_roles()
					for r in ("Stock User", "Stock Manager", "Sales Manager", "Nexus POS Manager", "System Manager")
				)
			)
		)
		from pos_next.api.utilities import user_can_view_cost_price, user_is_pos_manager

		settings["cost_price_visibility"] = settings.get("cost_price_visibility") or "Managers Only"
		settings["user_can_manage_pos_settings"] = cint(user_is_pos_manager())
		settings["user_can_view_cost_price"] = cint(
			user_can_view_cost_price(pos_profile_doc.name, settings.get("cost_price_visibility"))
		)

		return settings
	except Exception:
		frappe.log_error(frappe.get_traceback(), "Get POS Settings Error")
		return DEFAULT_POS_SETTINGS.copy()


def _get_payment_methods(pos_profile_name):
	"""
	Get available payment methods for the POS Profile.

	Uses a single JOIN query to fetch payment methods with their types
	from Mode of Payment, avoiding N+1 query problem.

	Args:
		pos_profile_name: Name of the POS Profile

	Returns:
		list[dict]: Payment methods with fields:
			- mode_of_payment: str
			- default: int (0 or 1)
			- allow_in_returns: int (0 or 1)
			- type: str ("Cash", "Bank", etc.)
	"""
	try:
		company = frappe.db.get_value("POS Profile", pos_profile_name, "company")

		POSPaymentMethod = DocType("POS Payment Method")
		ModeOfPayment = DocType("Mode of Payment")
		ModeOfPaymentAccount = DocType("Mode of Payment Account")
		Account = DocType("Account")

		payment_methods = (
			frappe.qb.from_(POSPaymentMethod)
			.left_join(ModeOfPayment)
			.on(POSPaymentMethod.mode_of_payment == ModeOfPayment.name)
			.left_join(ModeOfPaymentAccount)
			.on(
				(ModeOfPaymentAccount.parent == ModeOfPayment.name)
				& (ModeOfPaymentAccount.company == company)
			)
			.left_join(Account)
			.on(Account.name == ModeOfPaymentAccount.default_account)
			.select(
				POSPaymentMethod.mode_of_payment,
				POSPaymentMethod.default,
				POSPaymentMethod.allow_in_returns,
				Coalesce(ModeOfPayment.type, "Cash").as_("type"),
				Coalesce(Account.account_type, "").as_("account_type"),
				Coalesce(Account.name, "").as_("account"),
				Coalesce(Account.account_name, "").as_("account_name"),
				Coalesce(Account.account_number, "").as_("account_number"),
			)
			.where(POSPaymentMethod.parent == pos_profile_name)
			.orderby(POSPaymentMethod.idx)
			.run(as_dict=True)
		)
		if (
			company
			and payment_methods
			and frappe.db.has_column("Mode of Payment Account", "custom_cuenta_con_factura")
		):
			mode_names = [m["mode_of_payment"] for m in payment_methods if m.get("mode_of_payment")]
			if mode_names:
				cf_rows = frappe.get_all(
					"Mode of Payment Account",
					filters={
						"company": company,
						"parent": ["in", mode_names],
						"custom_cuenta_con_factura": ["is", "set"],
					},
					fields=["parent", "custom_cuenta_con_factura"],
					limit_page_length=0,
				)
				cf_by_mode = {
					row.parent: row.custom_cuenta_con_factura
					for row in cf_rows
					if row.custom_cuenta_con_factura
				}
				cf_accounts = list(set(cf_by_mode.values()))
				acc_meta = {}
				if cf_accounts:
					for acc in frappe.get_all(
						"Account",
						filters={"name": ["in", cf_accounts]},
						fields=["name", "account_name", "account_number"],
						limit_page_length=0,
					):
						acc_meta[acc.name] = acc
				for method in payment_methods:
					cf_acc = cf_by_mode.get(method.get("mode_of_payment"))
					if cf_acc and cf_acc in acc_meta:
						info = acc_meta[cf_acc]
						method["cf_account"] = info.name
						method["cf_account_name"] = info.account_name or ""
						method["cf_account_number"] = info.account_number or ""
						method["sf_account"] = method.get("account") or ""
						method["sf_account_name"] = method.get("account_name") or ""
						method["sf_account_number"] = method.get("account_number") or ""
		return payment_methods
	except Exception:
		frappe.log_error(frappe.get_traceback(), "Get Payment Methods Error")
		return []
