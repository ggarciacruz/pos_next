"""
POS Next Customer API
Handles customer search, creation, and management for POS operations
"""

import frappe
from frappe import _


def _ensure_customer_billing_fields():
	"""Ensure Customer has custom_razon_social field for billing name / Razón Social."""
	try:
		if not frappe.get_meta("Customer").has_field("custom_razon_social"):
			if not frappe.db.exists("Custom Field", "Customer-custom_razon_social"):
				frappe.get_doc(
					{
						"doctype": "Custom Field",
						"dt": "Customer",
						"fieldname": "custom_razon_social",
						"label": "Razón Social / Nombre a Facturar",
						"fieldtype": "Data",
						"insert_after": "tax_id",
					}
				).insert(ignore_permissions=True)
				frappe.clear_cache(doctype="Customer")
	except Exception:
		pass


@frappe.whitelist()
def get_customers(search_term="", pos_profile=None, limit=20, modified_since=None):
	"""
	Search customers for inline customer selection in POS.

	Args:
	    search_term (str): Search query (name, mobile, or customer ID)
	    pos_profile (str): POS Profile to filter by customer group
	    limit (int): Maximum number of results to return
	    modified_since (str): Fetch customers modified after this timestamp (ISO format)

	Returns:
	    list: List of customer dictionaries with name, customer_name, mobile_no, email_id, disabled
	"""
	try:
		_ensure_customer_billing_fields()
		customer_meta = frappe.get_meta("Customer")
		has_razon_social = customer_meta.has_field("custom_razon_social")

		frappe.logger().debug(
			f"get_customers called with search_term={search_term}, pos_profile={pos_profile}, limit={limit}, modified_since={modified_since}"
		)

		filters = {}
		or_filters = []
		default_customer = ""

		# Filter by POS Profile customer group if specified
		if pos_profile:
			frappe.logger().debug(f"Loading POS Profile: {pos_profile}")
			profile_doc = frappe.get_cached_doc("POS Profile", pos_profile)
			default_customer = (getattr(profile_doc, "customer", None) or "").strip()
			# Check if customer_group field exists (it may not exist in all versions)
			if hasattr(profile_doc, "customer_group") and profile_doc.customer_group:
				filters["customer_group"] = profile_doc.customer_group
				frappe.logger().debug(f"Filtering by customer_group: {profile_doc.customer_group}")

		if modified_since:
			# Delta sync: include disabled customers so frontend can purge them
			filters["modified"] = [">=", modified_since]
		else:
			# Full fetch: only active customers
			filters["disabled"] = 0

		search_term = (search_term or "").strip()
		if search_term:
			like_term = f"%{search_term}%"
			or_filters = [
				["Customer", "name", "like", like_term],
				["Customer", "customer_name", "like", like_term],
				["Customer", "mobile_no", "like", like_term],
				["Customer", "email_id", "like", like_term],
				["Customer", "tax_id", "like", like_term],
			]
			if has_razon_social:
				or_filters.append(["Customer", "custom_razon_social", "like", like_term])

		fields = [
			"name",
			"customer_name",
			"mobile_no",
			"email_id",
			"tax_id",
			"primary_address",
			"customer_group",
			"territory",
			"disabled",
		]
		if has_razon_social:
			fields.append("custom_razon_social")

		limit_int = frappe.utils.cint(limit)
		customer_limit = limit_int if limit_int > 0 else frappe.db.count("Customer", filters)
		result = frappe.get_all(
			"Customer",
			filters=filters,
			or_filters=or_filters or None,
			fields=fields,
			limit=customer_limit,
			order_by="customer_name asc",
		)

		from pos_next.api.constants import get_safe_pos_settings_dict

		auto_select_default = (
			frappe.utils.cint(
				get_safe_pos_settings_dict(pos_profile, require_enabled=True).get(
					"auto_select_default_customer"
				)
			)
			if pos_profile
			else 0
		)

		if auto_select_default and default_customer:
			default_key = default_customer.lower()
			if not search_term and not modified_since:
				already_present = any(
					(c.get("name") or "").strip().lower() == default_key for c in result
				)
				if not already_present:
					extra_rows = frappe.get_all(
						"Customer",
						filters={**filters, "name": default_customer},
						fields=fields,
						limit=1,
					)
					if extra_rows:
						result.extend(extra_rows)

			result.sort(
				key=lambda c: (
					0
					if (
						(c.get("name") or "").strip().lower() == default_key
						or (c.get("customer_name") or "").strip().lower() == default_key
					)
					else 1,
					(c.get("customer_name") or c.get("name") or "").strip().upper(),
				)
			)
		else:
			result.sort(
				key=lambda c: (c.get("customer_name") or c.get("name") or "").strip().upper()
			)
		if limit_int > 0:
			result = result[:limit_int]

		frappe.logger().debug(f"get_customers returned {len(result)} customers")
		return result
	except Exception as e:
		frappe.logger().error(f"Error in get_customers: {e!s}")
		frappe.logger().error(frappe.get_traceback())
		frappe.throw(_("Error fetching customers: {0}").format(str(e)))


def _resolve_leaf_customer_group(customer_group=None, pos_profile=None):
	"""Resolve a valid non-group (leaf) Customer Group for POS customer creation."""
	candidate = (customer_group or "").strip()
	if candidate and frappe.db.exists("Customer Group", candidate):
		if not frappe.db.get_value("Customer Group", candidate, "is_group"):
			return candidate

	if pos_profile and frappe.db.exists("POS Profile", pos_profile):
		try:
			profile_doc = frappe.get_cached_doc("POS Profile", pos_profile)
			for row in getattr(profile_doc, "customer_groups", None) or []:
				group_name = getattr(row, "customer_group", None)
				if group_name and frappe.db.exists("Customer Group", group_name):
					if not frappe.db.get_value("Customer Group", group_name, "is_group"):
						return group_name
			profile_group = getattr(profile_doc, "customer_group", None)
			if profile_group and frappe.db.exists("Customer Group", profile_group):
				if not frappe.db.get_value("Customer Group", profile_group, "is_group"):
					return profile_group
		except Exception:
			pass

	settings_group = frappe.db.get_single_value("Selling Settings", "customer_group")
	if settings_group and frappe.db.exists("Customer Group", settings_group):
		if not frappe.db.get_value("Customer Group", settings_group, "is_group"):
			return settings_group

	individual_group = frappe.db.get_value(
		"Customer Group", {"name": "Individual", "is_group": 0}, "name"
	)
	if individual_group:
		return individual_group

	return (
		frappe.db.get_value("Customer Group", {"is_group": 0}, "name", order_by="lft asc")
		or frappe.db.get_value("Customer Group", {}, "name", order_by="lft asc")
	)


def _resolve_country_for_pos(pos_profile=None, company=None):
	"""Resolve country from POS Profile, Company, or System Settings without extra permissions."""
	country = None
	if pos_profile and frappe.db.exists("POS Profile", pos_profile):
		country = frappe.db.get_value("POS Profile", pos_profile, "country")
		if not company:
			company = frappe.db.get_value("POS Profile", pos_profile, "company")
	if not country and company and frappe.db.exists("Company", company):
		country = frappe.db.get_value("Company", company, "country")
	if not country:
		country = frappe.db.get_single_value("System Settings", "country")
	return (country or "Bolivia").strip()


def _resolve_leaf_territory(territory=None, pos_profile=None, company=None):
	"""Resolve a valid non-group (leaf) Territory for POS customer creation."""
	candidate = (territory or "").strip()
	if candidate and frappe.db.exists("Territory", candidate):
		if not frappe.db.get_value("Territory", candidate, "is_group"):
			return candidate

	if pos_profile and frappe.db.exists("POS Profile", pos_profile):
		profile_territory = None
		if frappe.db.has_column("POS Profile", "territory"):
			profile_territory = frappe.db.get_value("POS Profile", pos_profile, "territory")
		if profile_territory and frappe.db.exists("Territory", profile_territory):
			if not frappe.db.get_value("Territory", profile_territory, "is_group"):
				return profile_territory

	settings_territory = frappe.db.get_single_value("Selling Settings", "territory")
	if settings_territory and frappe.db.exists("Territory", settings_territory):
		if not frappe.db.get_value("Territory", settings_territory, "is_group"):
			return settings_territory

	leaf_territories = frappe.get_all(
		"Territory",
		filters={"is_group": 0},
		pluck="name",
		order_by="lft asc",
		ignore_permissions=True,
	)
	if leaf_territories:
		country = _resolve_country_for_pos(pos_profile=pos_profile, company=company).lower()
		for leaf in leaf_territories:
			if leaf.lower() == country:
				return leaf
		for leaf in leaf_territories:
			leaf_lower = leaf.lower()
			if country and (country in leaf_lower or leaf_lower in country):
				return leaf
		return leaf_territories[0]

	return frappe.db.get_value("Territory", {}, "name", order_by="lft asc")


@frappe.whitelist()
def get_customer_form_defaults(pos_profile=None):
	"""Return safe customer creation defaults and leaf options without requiring Selling Settings/POS Profile read permissions."""
	if not (
		frappe.has_permission("Customer", "read")
		or frappe.has_permission("Customer", "create")
		or frappe.has_permission("Customer", "write")
	):
		frappe.throw(_("Not permitted"), frappe.PermissionError)

	country = _resolve_country_for_pos(pos_profile=pos_profile)
	customer_groups = frappe.get_all(
		"Customer Group",
		filters={"is_group": 0},
		pluck="name",
		order_by="lft asc",
	)
	territories = frappe.get_all(
		"Territory",
		filters={"is_group": 0},
		pluck="name",
		order_by="lft asc",
	)

	return {
		"customer_group": _resolve_leaf_customer_group(pos_profile=pos_profile),
		"territory": _resolve_leaf_territory(pos_profile=pos_profile),
		"country": country,
		"customer_groups": customer_groups,
		"territories": territories,
		"can_create": bool(frappe.has_permission("Customer", "create")),
		"can_write": bool(
			frappe.has_permission("Customer", "write") or frappe.has_permission("Customer", "create")
		),
	}


def _normalize_upper_customer_text(value: str | None) -> str:
	"""Collapse repeated whitespace and standardize customer names / Razón Social to UPPERCASE."""
	return " ".join((value or "").strip().split()).upper()


def _is_protected_pos_walkin_customer(customer: str | None) -> bool:
	"""Return True if customer is a protected default walk-in customer for an active auto-select POS Profile."""
	cust = (customer or "").strip().lower()
	if not cust:
		return False
	if cust in ("clientes varios", "cliente nueva era"):
		return True
	from pos_next.api.constants import get_safe_pos_settings_dict

	profiles = frappe.get_all(
		"POS Profile",
		filters={"disabled": 0},
		fields=["name", "customer"],
	)
	for row in profiles:
		dc = (row.get("customer") or "").strip().lower()
		if dc and dc == cust:
			settings = get_safe_pos_settings_dict(row.get("name"), require_enabled=True)
			if frappe.utils.cint(settings.get("auto_select_default_customer")):
				return True
	return False


@frappe.whitelist()
def create_customer(
	customer_name,
	mobile_no=None,
	email_id=None,
	customer_group=None,
	territory=None,
	company=None,
	pos_profile=None,
	custom_governorate=None,
	custom_district=None,
	tax_id=None,
	custom_razon_social=None,
	primary_address=None,
):
	"""
	Create a new customer from POS.

	Args:
	    customer_name (str): Customer name (required)
	    mobile_no (str): Mobile number (optional)
	    email_id (str): Email address (optional)
	    customer_group (str): Customer group (default: non-group from POS Profile / Selling Settings)
	    territory (str): Territory (default: non-group from POS Profile / Selling Settings / Country)
	    company (str): Company (optional, used to auto-assign loyalty program)
	    pos_profile (str): POS Profile (optional, preferred for context-aware loyalty assignment)
	    custom_governorate (str): Governorate (optional)
	    custom_district (str): District (optional, must belong to the governorate)
	    tax_id (str): Tax ID / NIT / CI (optional)
	    custom_razon_social (str): Legal billing name / Razón Social (optional)
	    primary_address (str): Primary delivery address / puesto (optional)

	Returns:
	    dict: Created customer document
	"""
	# Check if user has permission to create customers
	if not frappe.has_permission("Customer", "create"):
		frappe.throw(_("You don't have permission to create customers"), frappe.PermissionError)

	if not customer_name or not customer_name.strip():
		frappe.throw(_("Customer name is required"))

	_ensure_customer_billing_fields()
	customer_meta = frappe.get_meta("Customer")

	loyalty_program = get_default_loyalty_program_from_settings(
		company=company,
		pos_profile=pos_profile,
	)

	resolved_customer_group = _resolve_leaf_customer_group(customer_group, pos_profile=pos_profile)
	resolved_territory = _resolve_leaf_territory(
		territory, pos_profile=pos_profile, company=company
	)

	clean_customer_name = _normalize_upper_customer_text(customer_name)
	clean_razon_social = _normalize_upper_customer_text(custom_razon_social) or None

	customer_dict = {
		"doctype": "Customer",
		"customer_name": clean_customer_name,
		"customer_type": "Individual",
		"customer_group": resolved_customer_group,
		"territory": resolved_territory,
		"mobile_no": (mobile_no or "").strip(),
		"email_id": (email_id or "").strip(),
		"loyalty_program": loyalty_program,
		"tax_id": (tax_id or "").strip(),
		"primary_address": (primary_address or "").strip() or None,
	}
	if customer_meta.has_field("custom_razon_social"):
		customer_dict["custom_razon_social"] = clean_razon_social
	if customer_meta.has_field("custom_governorate") and custom_governorate:
		customer_dict["custom_governorate"] = custom_governorate
	if customer_meta.has_field("custom_district") and custom_district:
		customer_dict["custom_district"] = custom_district

	customer = frappe.get_doc(customer_dict)

	frappe.flags.pos_next_customer_company = company
	frappe.flags.pos_next_customer_pos_profile = pos_profile
	try:
		customer.insert(ignore_permissions=True)
		if primary_address and primary_address.strip():
			customer.db_set("primary_address", primary_address.strip(), update_modified=False)
			customer.primary_address = primary_address.strip()
	finally:
		frappe.flags.pos_next_customer_company = None
		frappe.flags.pos_next_customer_pos_profile = None

	return customer.as_dict()


@frappe.whitelist()
def update_customer(
	customer=None,
	name=None,
	customer_name=None,
	mobile_no=None,
	email_id=None,
	tax_id=None,
	custom_razon_social=None,
	primary_address=None,
	customer_group=None,
	territory=None,
	custom_governorate=None,
	custom_district=None,
):
	"""
	Update an existing customer from POS safely.
	"""
	customer = customer or name
	if not customer or not frappe.db.exists("Customer", customer):
		frappe.throw(_("Customer {0} not found").format(customer or ""))

	if not (frappe.has_permission("Customer", "write") or frappe.has_permission("Customer", "create")):
		frappe.throw(_("You don't have permission to update customers"), frappe.PermissionError)

	if _is_protected_pos_walkin_customer(customer):
		frappe.throw(
			_(
				"El cliente genérico del POS ({0}) no puede editarse. Use el botón '+' para registrar un cliente nuevo."
			).format(customer)
		)

	_ensure_customer_billing_fields()
	customer_meta = frappe.get_meta("Customer")
	doc = frappe.get_doc("Customer", customer)
	doc.flags.ignore_permissions = True

	if customer_name is not None and customer_name.strip():
		normalized_cname = _normalize_upper_customer_text(customer_name)
		if normalized_cname in ("CLIENTES VARIOS", "CLIENTE NUEVA ERA"):
			frappe.throw(_("El nombre '{0}' está reservado para el cliente genérico del POS.").format(normalized_cname))
		doc.customer_name = normalized_cname
	if mobile_no is not None:
		doc.mobile_no = mobile_no.strip()
	if email_id is not None:
		doc.email_id = email_id.strip()
	if tax_id is not None:
		doc.tax_id = tax_id.strip()
	if primary_address is not None:
		doc.primary_address = primary_address.strip() or None
	if customer_meta.has_field("custom_razon_social") and custom_razon_social is not None:
		doc.custom_razon_social = _normalize_upper_customer_text(custom_razon_social) or None
	if customer_group and frappe.db.get_value("Customer Group", customer_group, "is_group") == 0:
		doc.customer_group = customer_group
	if territory and frappe.db.exists("Territory", territory):
		doc.territory = _resolve_leaf_territory(territory)
	if customer_meta.has_field("custom_governorate") and custom_governorate is not None:
		doc.custom_governorate = custom_governorate or None
	if customer_meta.has_field("custom_district") and custom_district is not None:
		doc.custom_district = custom_district or None

	doc.save(ignore_permissions=True)

	# Ensure direct fields on Customer table stay synced even if primary contact already existed
	if mobile_no is not None:
		doc.db_set("mobile_no", mobile_no.strip(), update_modified=False)
	if email_id is not None:
		doc.db_set("email_id", email_id.strip(), update_modified=False)
	if primary_address is not None:
		doc.db_set("primary_address", primary_address.strip() or None, update_modified=False)

	frappe.clear_document_cache("Customer", doc.name)
	return doc.as_dict()


def get_default_loyalty_program(company):
	"""
	Get the default loyalty program for a company.
	Prefers programs with auto_opt_in enabled.

	Args:
	    company (str): Company name

	Returns:
	    str: Loyalty program name or None
	"""
	# First try to find a loyalty program with auto_opt_in for the company
	loyalty_program = frappe.db.get_value("Loyalty Program", {"company": company, "auto_opt_in": 1}, "name")

	if loyalty_program:
		return loyalty_program

	# Fallback: any loyalty program for the company
	loyalty_program = frappe.db.get_value("Loyalty Program", {"company": company}, "name")

	return loyalty_program


def auto_assign_loyalty_program(doc, method=None):
	"""
	Auto-assign loyalty program to newly created customers.
	Called as after_insert hook on Customer doctype.

	Uses the default_loyalty_program from POS Settings.
	If no loyalty program is configured in POS Settings, no auto-assignment occurs.

	Args:
	    doc: Customer document
	    method: Hook method name (not used)
	"""
	# Skip if customer already has a loyalty program
	if doc.loyalty_program:
		return

	company, pos_profile = _get_customer_assignment_context()
	loyalty_program = get_default_loyalty_program_from_settings(
		company=company,
		pos_profile=pos_profile,
	)

	if loyalty_program:
		# Use db_set to avoid triggering validate hooks again
		doc.db_set("loyalty_program", loyalty_program, update_modified=False)
		frappe.logger().info(f"Auto-assigned loyalty program '{loyalty_program}' to customer '{doc.name}'")


def _get_customer_assignment_context():
	"""Get company/profile context for customer auto-assignment from the current request."""
	company = getattr(frappe.flags, "pos_next_customer_company", None)
	pos_profile = getattr(frappe.flags, "pos_next_customer_pos_profile", None)

	form_dict = getattr(frappe.local, "form_dict", None)
	if form_dict:
		company = company or form_dict.get("company")
		pos_profile = pos_profile or form_dict.get("pos_profile")

	return company, pos_profile


def get_default_loyalty_program_from_settings(company=None, pos_profile=None):
	"""
	Get the default loyalty program from POS Settings using explicit context.
	Returns a program only when the company/profile context is clear enough to avoid
	assigning the wrong loyalty program.

	Returns:
	    str: Loyalty program name or None if not configured
	"""
	if pos_profile:
		pos_settings = frappe.db.get_value(
			"POS Settings",
			{"enabled": 1, "pos_profile": pos_profile},
			"default_loyalty_program",
		)
		return pos_settings or None

	if not company:
		return None

	pos_settings = frappe.get_all(
		"POS Settings",
		filters={"enabled": 1, "default_loyalty_program": ["is", "set"]},
		fields=["pos_profile", "default_loyalty_program"],
		order_by="modified desc",
	)

	company_programs = []
	for row in pos_settings:
		profile_company = frappe.get_cached_value("POS Profile", row.pos_profile, "company")
		if profile_company == company:
			company_programs.append(row.default_loyalty_program)

	unique_programs = list(dict.fromkeys(program for program in company_programs if program))
	if len(unique_programs) == 1:
		return unique_programs[0]

	return None


@frappe.whitelist()
def get_customer_details(customer):
	"""
	Get detailed customer information.

	Args:
	    customer (str): Customer ID

	Returns:
	    dict: Customer details
	"""
	if not customer:
		frappe.throw(_("Customer is required"))

	return frappe.get_cached_doc("Customer", customer).as_dict()
