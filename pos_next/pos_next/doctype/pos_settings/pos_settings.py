# Copyright (c) 2025, Youssef Restom and contributors
# For license information, please see license.txt

import frappe
from frappe.model.document import Document
from frappe.utils import cint, flt


class POSSettings(Document):
	def validate(self):
		"""Validate POS Settings"""
		# Guard against None values and validate discount percentage
		max_discount = flt(self.max_discount_allowed)
		if max_discount < 0 or max_discount > 100:
			frappe.throw("Max Discount Allowed must be between 0 and 100")

		# Guard against None values and validate search limit
		if self.use_limit_search:
			search_limit = cint(self.search_limit)
			if search_limit <= 0:
				frappe.throw("Search Limit must be greater than 0")

		# Validate use_exact_amount cannot be enabled with credit sale or partial payment
		if cint(self.use_exact_amount):
			if cint(self.allow_credit_sale):
				frappe.throw(
					"'Use Exact Amount for Non-Cash' cannot be enabled together with 'Allow Credit Sale'. "
					"Please disable Credit Sale first."
				)
			if cint(self.allow_partial_payment):
				frappe.throw(
					"'Use Exact Amount for Non-Cash' cannot be enabled together with 'Allow Partial Payment'. "
					"Please disable Partial Payment first."
				)

		self.validate_cash_difference_accounts()

	def validate_cash_difference_accounts(self):
		"""Ensure configured cash difference accounts are leaf accounts belonging to the POS Profile company."""
		from frappe import _

		if not self.pos_profile:
			return
		profile_company = frappe.db.get_value("POS Profile", self.pos_profile, "company")
		for fieldname, label in (
			("cash_shortage_account", _("Cuenta de Gasto para Faltantes de Caja")),
			("cash_overage_account", _("Cuenta de Ingreso para Sobrantes de Caja")),
		):
			account_name = self.get(fieldname)
			if not account_name:
				continue
			acc = frappe.db.get_value(
				"Account",
				account_name,
				["company", "is_group"],
				as_dict=True,
			)
			if not acc:
				frappe.throw(_("La cuenta seleccionada en {0} no existe.").format(label))
			if cint(acc.is_group):
				frappe.throw(
					_("La cuenta {0} ({1}) es una cuenta grupo; debe seleccionar una cuenta de movimiento.").format(
						account_name, label
					)
				)
			if profile_company and acc.company != profile_company:
				frappe.throw(
					_("La cuenta {0} ({1}) pertenece a la empresa {2}, distinta a {3}.").format(
						account_name, label, acc.company, profile_company
					)
				)

	def on_update(self):
		"""Sync allow_negative_stock with Stock Settings"""
		self.sync_negative_stock_setting()

	def sync_negative_stock_setting(self):
		"""
		Synchronize allow_negative_stock with Stock Settings.

		When enabled in POS Settings, it enables the global Stock Settings.
		When disabled, it only disables global Stock Settings if no other
		POS Settings have it enabled.

		Note: Runs in the same transaction as the save, no manual commits.
		"""
		current_stock_setting = cint(
			frappe.db.get_single_value("Stock Settings", "allow_negative_stock") or 0
		)

		if cint(self.allow_negative_stock):
			# Enable Stock Settings if not already enabled
			if not current_stock_setting:
				frappe.db.set_single_value("Stock Settings", "allow_negative_stock", 1, update_modified=False)
				frappe.msgprint(
					"Stock Settings 'Allow Negative Stock' has been automatically enabled.",
					indicator="green",
					alert=True,
				)
		else:
			# Only disable if no other enabled POS Settings have it enabled
			if current_stock_setting:
				# Use count for better performance and clarity
				other_enabled_count = frappe.db.count(
					"POS Settings",
					{
						"allow_negative_stock": 1,
						"enabled": 1,  # Only check enabled POS Settings
						"name": ["!=", self.name],
					},
				)

				if other_enabled_count == 0:
					frappe.db.set_single_value(
						"Stock Settings", "allow_negative_stock", 0, update_modified=False
					)
					frappe.msgprint(
						"Stock Settings 'Allow Negative Stock' has been automatically disabled.",
						indicator="orange",
						alert=True,
					)


@frappe.whitelist()
def get_pos_settings(pos_profile):
	"""
	Get POS Settings for a specific POS Profile.

	Also injects the current global Stock Settings value to show the actual
	source of truth, preventing confusion when the checkbox appears enabled
	but the global setting was changed elsewhere.
	"""
	from frappe import _

	if not pos_profile:
		return None

	# Check if user has access to this POS Profile
	has_access = frappe.db.exists("POS Profile User", {"parent": pos_profile, "user": frappe.session.user})

	if not has_access and not frappe.has_permission("POS Settings", "read"):
		frappe.throw(_("You don't have access to this POS Profile"))

	settings = frappe.db.get_value("POS Settings", {"pos_profile": pos_profile}, "*", as_dict=True)

	# If no settings exist, create default settings
	if not settings:
		settings = create_default_settings(pos_profile)

	# Inject the current global Stock Settings value for transparency
	# This helps UI reflect the actual state even if multiple POS Settings exist
	from pos_next.api.constants import DEFAULT_POS_SETTINGS, attach_resolved_print_formats

	has_dispatch_col = "enable_delivery_dispatch" in settings
	has_auto_cust_col = "auto_select_default_customer" in settings
	for k, v in DEFAULT_POS_SETTINGS.items():
		settings.setdefault(k, v)

	if not has_dispatch_col:
		settings["enable_delivery_dispatch"] = (
			1
			if (
				frappe.db.has_column("Sales Invoice", "custom_direccion_entrega")
				or frappe.db.has_column("Sales Order", "custom_direccion_entrega")
			)
			else 0
		)
	if not has_auto_cust_col:
		settings["auto_select_default_customer"] = (
			1 if "mdx_nueva_era" in frappe.get_installed_apps() else 0
		)
	settings["_profile_default_customer"] = (
		frappe.db.get_value("POS Profile", pos_profile, "customer") or ""
	)
	if not cint(settings.get("quotation_validity_days")):
		settings["quotation_validity_days"] = 3

	settings["_global_allow_negative_stock"] = cint(
		frappe.db.get_single_value("Stock Settings", "allow_negative_stock") or 0
	)
	attach_resolved_print_formats(settings, pos_profile=pos_profile)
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
		user_can_view_cost_price(pos_profile, settings.get("cost_price_visibility"))
	)

	return settings


def create_default_settings(pos_profile):
	"""Create default POS Settings for a POS Profile"""
	doc = frappe.new_doc("POS Settings")
	doc.pos_profile = pos_profile
	doc.enabled = 1
	doc.insert(ignore_permissions=True)

	from pos_next.api.constants import attach_resolved_print_formats

	res = doc.as_dict()
	attach_resolved_print_formats(res, pos_profile=pos_profile)
	res["user_can_manage_stock"] = cint(
		bool(
			frappe.has_permission("Stock Entry", "create")
			or frappe.has_permission("Stock Entry", "write")
			or any(
				r in frappe.get_roles()
				for r in ("Stock User", "Stock Manager", "Sales Manager", "Nexus POS Manager", "System Manager")
			)
		)
	)
	res["user_can_manage_items"] = cint(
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

	res["cost_price_visibility"] = res.get("cost_price_visibility") or "Managers Only"
	res["user_can_manage_pos_settings"] = cint(user_is_pos_manager())
	res["user_can_view_cost_price"] = cint(
		user_can_view_cost_price(pos_profile, res.get("cost_price_visibility"))
	)
	res["_profile_default_customer"] = (
		frappe.db.get_value("POS Profile", pos_profile, "customer") or ""
	)
	return res


@frappe.whitelist()
def update_pos_settings(pos_profile, settings):
	"""Update POS Settings for a POS Profile"""
	import json

	from frappe import _
	from pos_next.api.utilities import user_can_view_cost_price, user_is_pos_manager

	if isinstance(settings, str):
		settings = json.loads(settings)

	if not user_is_pos_manager():
		frappe.throw(
			_("Solo los administradores o gerentes del POS están autorizados para modificar la Configuración del POS."),
			frappe.PermissionError,
		)

	# Check if settings exist
	existing = frappe.db.exists("POS Settings", {"pos_profile": pos_profile})

	if existing:
		doc = frappe.get_doc("POS Settings", existing)
		doc.update(settings)
		doc.save(ignore_permissions=True)
	else:
		doc = frappe.new_doc("POS Settings")
		doc.pos_profile = pos_profile
		doc.update(settings)
		doc.insert(ignore_permissions=True)

	from pos_next.api.constants import attach_resolved_print_formats

	res = doc.as_dict()
	attach_resolved_print_formats(res, pos_profile=pos_profile)
	res["user_can_manage_stock"] = cint(
		bool(
			frappe.has_permission("Stock Entry", "create")
			or frappe.has_permission("Stock Entry", "write")
			or any(
				r in frappe.get_roles()
				for r in ("Stock User", "Stock Manager", "Sales Manager", "Nexus POS Manager", "System Manager")
			)
		)
	)
	res["user_can_manage_items"] = cint(
		bool(
			frappe.has_permission("Item", "create")
			or frappe.has_permission("Item", "write")
			or any(
				r in frappe.get_roles()
				for r in ("Stock User", "Stock Manager", "Sales Manager", "Nexus POS Manager", "System Manager")
			)
		)
	)
	res["cost_price_visibility"] = res.get("cost_price_visibility") or "Managers Only"
	res["user_can_manage_pos_settings"] = cint(user_is_pos_manager())
	res["user_can_view_cost_price"] = cint(
		user_can_view_cost_price(pos_profile, res.get("cost_price_visibility"))
	)
	res["_profile_default_customer"] = (
		frappe.db.get_value("POS Profile", pos_profile, "customer") or ""
	)
	return res
