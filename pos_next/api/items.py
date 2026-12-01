# Copyright (c) 2024, POS Next and contributors
# For license information, please see license.txt

import json
from collections import defaultdict

import frappe
from erpnext.stock.doctype.batch.batch import get_batch_qty
from erpnext.stock.get_item_details import get_item_details as erpnext_get_item_details
from frappe import _
from frappe.query_builder import DocType
from frappe.query_builder import functions as fn
from frappe.utils import cint, flt, nowdate

ITEM_RESULT_FIELDS = [
	"name as item_code",
	"item_name",
	"description",
	"stock_uom",
	"image",
	"is_stock_item",
	"has_batch_no",
	"has_serial_no",
	"item_group",
	"brand",
	"has_variants",
	"variant_of",
	"disabled",
	"safety_stock",
]

def get_item_result_columns():
	fields = [f"i.{col}" for col in ITEM_RESULT_FIELDS]
	if frappe.db and frappe.db.has_column("Item", "custom_medida"):
		fields.append("i.custom_medida")
	elif frappe.db and frappe.db.has_column("Item", "custom_formato"):
		fields.append("i.custom_formato as custom_medida")
	else:
		fields.append("'' as custom_medida")
	if frappe.db and frappe.db.has_column("Item", "custom_allow_pos_rate_edit"):
		fields.append("IFNULL(i.custom_allow_pos_rate_edit, 0) as custom_allow_pos_rate_edit")
	else:
		fields.append("0 as custom_allow_pos_rate_edit")
	return ",\n\t".join(fields)

def get_item_group_by_columns():
	fields = [f"i.{col.split(' as ')[0]}" for col in ITEM_RESULT_FIELDS]
	if frappe.db and frappe.db.has_column("Item", "custom_medida"):
		fields.append("i.custom_medida")
	elif frappe.db and frappe.db.has_column("Item", "custom_formato"):
		fields.append("i.custom_formato")
	if frappe.db and frappe.db.has_column("Item", "custom_allow_pos_rate_edit"):
		fields.append("i.custom_allow_pos_rate_edit")
	return ", ".join(fields)

ITEM_RESULT_COLUMNS = ",\n\t".join(ITEM_RESULT_FIELDS)


def get_stock_availability(item_code, warehouse):
	"""Return total available quantity for an item in the given warehouse."""
	if not warehouse:
		return 0.0

	warehouses = [warehouse]
	if frappe.db.get_value("Warehouse", warehouse, "is_group"):
		# Include all child warehouses when a group warehouse is set
		warehouses = frappe.db.get_descendants("Warehouse", warehouse) or []

	Bin = DocType("Bin")
	result = (
		frappe.qb.from_(Bin)
		.select(fn.Sum(Bin.actual_qty).as_("actual_qty"))
		.where(Bin.item_code == item_code)
		.where(Bin.warehouse.isin(warehouses))
		.run(as_dict=True)
	)

	return flt(result[0].actual_qty) if result and result[0].actual_qty else 0.0


def get_item_detail(item, doc=None, warehouse=None, price_list=None, company=None):
	"""
	Get comprehensive item details including batch/serial data, pricing, and stock information.

	This function enriches basic item data with real-time information needed for POS transactions:
	- Batch numbers with expiry dates (for batch-tracked items)
	- Serial numbers (for serial-tracked items)
	- Pricing with multi-currency support
	- UOM conversions
	- Stock availability
	- Item attributes (group, brand)

	Batch Tracking:
	===============
	For items with has_batch_no=1, returns all active batches with:
	- Available quantity per batch
	- Expiry dates (excludes expired batches)
	- Manufacturing dates
	- Only includes batches with qty > 0 and not disabled

	Serial Number Tracking:
	=======================
	For items with has_serial_no=1, returns all available serial numbers:
	- Only Active serial numbers
	- From specified warehouse only
	- Serial numbers are unique identifiers for individual units

	Multi-Currency Pricing:
	=======================
	Handles price lists in different currencies with automatic conversion:
	- Fetches exchange rates from price list currency to company currency
	- Applies conversion factors (plc_conversion_rate)
	- Falls back to 1:1 if exchange rate unavailable (with error logging)

	UOM (Unit of Measure) Handling:
	================================
	Returns all UOM conversions for the item:
	- Stock UOM (base unit)
	- Alternative UOMs with conversion factors
	- Example: Item sold in "Box" but stocked in "Pcs" (1 Box = 12 Pcs)

	Args:
		item (dict|str): Item data dict or JSON string with at least:
						 - item_code: Item identifier (required)
						 - has_batch_no: 1 if batch tracked
						 - has_serial_no: 1 if serial tracked
						 - qty: Quantity (default: 1)
		doc (frappe.Document, optional): Sales Invoice document for context
		warehouse (str, optional): Warehouse for stock/batch/serial lookup
		price_list (str, optional): Selling price list name
		company (str, optional): Company for currency conversion

	Returns:
		dict: Enriched item details containing:
			  - All ERPNext item_details (rate, tax, etc.)
			  - actual_qty: Stock available in warehouse
			  - batch_no_data: List of available batches with expiry dates
			  - serial_no_data: List of available serial numbers
			  - max_discount: Maximum discount allowed
			  - item_uoms: Alternative UOMs with conversion factors
			  - item_group, brand: For offer eligibility checking

	Example:
		>>> item = {"item_code": "LAPTOP-001", "has_serial_no": 1, "qty": 1}
		>>> details = get_item_detail(
		...     item=json.dumps(item),
		...     warehouse="Main Store",
		...     price_list="Standard Selling",
		...     company="My Company",
		... )
		>>> print(details["serial_no_data"])
		[{"serial_no": "SN001"}, {"serial_no": "SN002"}]

	Database Queries:
		- Batches: 1 query (only if has_batch_no=1)
		- Serial Numbers: 1 query (only if has_serial_no=1)
		- Item Details: 1 query via ERPNext's get_item_details
		- Stock: 1 query (only if is_stock_item=1)
		- UOMs: 1 query for conversion details
		Total: 2-5 queries depending on item type
	"""
	# Parse item data (accept both JSON string and dict)
	item = json.loads(item) if isinstance(item, str) else item
	today = nowdate()
	item_code = item.get("item_code")
	batch_no_data = []
	serial_no_data = []

	# ===========================================================================
	# BATCH TRACKING: Get available batches with expiry filtering
	# ===========================================================================
	# For batch-tracked items (e.g., medicines, perishables), return only:
	# 1. Batches with qty > 0 (available stock)
	# 2. Non-expired batches (expiry_date > today or no expiry)
	# 3. Enabled batches (disabled = 0)
	#
	# Sorted by: Expiry date (FIFO - First to Expire, First Out)
	#
	# Use Case: POS cashier selects batch when adding item to cart
	# Example: Medicine "ABC" has 3 batches:
	#   - Batch A: 50 qty, expires in 2 days → INCLUDED (sell first!)
	#   - Batch B: 100 qty, expires in 30 days → INCLUDED
	#   - Batch C: 20 qty, expired yesterday → EXCLUDED
	if warehouse and item.get("has_batch_no"):
		# Get all batches with available quantity for this item in warehouse
		batch_list = get_batch_qty(warehouse=warehouse, item_code=item_code)
		if batch_list:
			for batch in batch_list:
				# Filter 1: Only batches with available stock
				if batch.qty > 0 and batch.batch_no:
					# Fetch batch metadata (expiry, manufacturing dates, disabled status)
					batch_doc = frappe.get_cached_doc("Batch", batch.batch_no)

					# Filter 2: Exclude expired batches
					# Filter 3: Exclude disabled batches
					is_not_expired = str(batch_doc.expiry_date) > str(today) or batch_doc.expiry_date in [
						"",
						None,
					]
					is_enabled = batch_doc.disabled == 0

					if is_not_expired and is_enabled:
						batch_no_data.append(
							{
								"batch_no": batch.batch_no,
								"batch_qty": batch.qty,
								"expiry_date": batch_doc.expiry_date,
								"manufacturing_date": batch_doc.manufacturing_date,
							}
						)

			# Garantizar ordenamiento estricto FEFO (primero el lote más próximo a vencer)
			batch_no_data.sort(
				key=lambda b: (str(b.get("expiry_date") or "9999-12-31"), str(b.get("batch_no") or ""))
			)

	# ===========================================================================
	# SERIAL NUMBER TRACKING: Get available serial numbers
	# ===========================================================================
	# For serial-tracked items (e.g., laptops, phones), return only:
	# 1. Serial numbers with status = "Active" (not sold/scrapped)
	# 2. Serial numbers in the specified warehouse
	#
	# Serial numbers are unique identifiers for individual item units.
	# Each serial number can only be sold once.
	#
	# Use Case: POS cashier scans or selects serial number when selling
	# Example: Laptop "XYZ" has serial numbers:
	#   - SN001 (Active, Main Store) → INCLUDED
	#   - SN002 (Active, Main Store) → INCLUDED
	#   - SN003 (Delivered, Main Store) → EXCLUDED (already sold)
	#   - SN004 (Active, Branch Store) → EXCLUDED (different warehouse)
	if warehouse and item.get("has_serial_no"):
		serial_no_data = frappe.get_all(
			"Serial No",
			filters={
				"item_code": item_code,
				"status": "Active",  # Only available serial numbers
				"warehouse": warehouse,  # From specified warehouse only
			},
			fields=["name as serial_no"],
		)

	item["selling_price_list"] = price_list

	# Handle multi-currency
	if company:
		company_currency = frappe.db.get_value("Company", company, "default_currency")
		price_list_currency = company_currency
		if price_list:
			price_list_currency = (
				frappe.db.get_value("Price List", price_list, "currency") or company_currency
			)

		exchange_rate = 1
		if price_list_currency != company_currency:
			from erpnext.setup.utils import get_exchange_rate

			try:
				exchange_rate = get_exchange_rate(price_list_currency, company_currency, today)
			except Exception:
				frappe.log_error(
					f"Missing exchange rate from {price_list_currency} to {company_currency}", "POS Next"
				)

		item["price_list_currency"] = price_list_currency
		item["plc_conversion_rate"] = exchange_rate
		item["conversion_rate"] = exchange_rate

		if doc:
			doc.price_list_currency = price_list_currency
			doc.plc_conversion_rate = exchange_rate
			doc.conversion_rate = exchange_rate

	# Add company to the item args
	if company:
		item["company"] = company

	# Create a proper doc structure with company
	if not doc and company:
		doc = frappe._dict({"doctype": "Sales Invoice", "company": company})

	# Fetch all needed Item fields in a single query (performance optimization)
	item_detail_fields = ["max_discount", "item_group", "brand", "stock_uom"]
	has_allow_rate_edit = bool(
		frappe.db and frappe.db.has_column("Item", "custom_allow_pos_rate_edit")
	)
	if has_allow_rate_edit:
		item_detail_fields.append("custom_allow_pos_rate_edit")
	item_data = frappe.db.get_value("Item", item_code, item_detail_fields, as_dict=True) or {}

	# Prepare args dict for get_item_details - only include necessary fields
	args = frappe._dict(
		{
			"doctype": "Sales Invoice",
			"item_code": item.get("item_code"),
			"company": item.get("company"),
			"qty": item.get("qty", 1),
			"uom": item.get("uom"),  # Include UOM to fetch correct price list rate
			"selling_price_list": item.get("selling_price_list"),
			"price_list_currency": item.get("price_list_currency"),
			"plc_conversion_rate": item.get("plc_conversion_rate"),
			"conversion_rate": item.get("conversion_rate"),
		}
	)

	res = erpnext_get_item_details(args, doc)

	if item.get("is_stock_item") and warehouse:
		res["actual_qty"] = get_stock_availability(item_code, warehouse)

	res["max_discount"] = item_data.get("max_discount")
	res["batch_no_data"] = batch_no_data
	res["serial_no_data"] = serial_no_data
	res["item_group"] = item_data.get("item_group")
	res["brand"] = item_data.get("brand")
	res["custom_allow_pos_rate_edit"] = cint(item_data.get("custom_allow_pos_rate_edit") or 0)

	# Add UOMs data
	uoms = frappe.get_all(
		"UOM Conversion Detail",
		filters={"parent": item_code},
		fields=["uom", "conversion_factor"],
	)

	# Add stock UOM if not already in uoms list
	stock_uom = item_data.get("stock_uom")
	if stock_uom and not any(u.get("uom") == stock_uom for u in uoms):
		uoms.append({"uom": stock_uom, "conversion_factor": 1.0})

	res["item_uoms"] = uoms

	return res


@frappe.whitelist()
def search_by_barcode(barcode, pos_profile):
	"""Search item by barcode"""
	try:
		# Parse pos_profile if it's a JSON string
		if isinstance(pos_profile, str):
			try:
				pos_profile = json.loads(pos_profile)
			except (json.JSONDecodeError, ValueError):
				pass  # It's already a plain string

		# Ensure pos_profile is a string (handle dict or string input)
		if isinstance(pos_profile, dict):
			pos_profile = pos_profile.get("name") or pos_profile.get("pos_profile")

		if not pos_profile:
			frappe.throw(_("POS Profile is required"))

		# Try to resolve weighted/priced barcodes if barcode_resolver is available
		resolved_barcode_data = None
		effective_barcode = barcode
		from pos_next.services.barcode import resolve_barcode

		resolved_barcode_data = resolve_barcode(barcode, pos_profile)
		if resolved_barcode_data and resolved_barcode_data.get("item_barcode"):
			effective_barcode = resolved_barcode_data["item_barcode"]

		# Search for item by barcode - also get UOM if barcode has specific UOM
		barcode_data = frappe.db.get_value(
			"Item Barcode", {"barcode": effective_barcode}, ["parent", "uom"], as_dict=True
		)

		if barcode_data:
			item_code = barcode_data.parent
			barcode_uom = barcode_data.uom
		else:
			# Try searching in item code field directly
			item_code = frappe.db.get_value("Item", {"name": effective_barcode})
			barcode_uom = None

		if not item_code:
			frappe.throw(_("Item with barcode {0} not found").format(barcode))

		# Get POS Profile details
		pos_profile_doc = frappe.get_cached_doc("POS Profile", pos_profile)

		# Validate POS Profile has required fields
		if not pos_profile_doc.warehouse:
			frappe.throw(_("Warehouse not set in POS Profile {0}").format(pos_profile))
		if not pos_profile_doc.selling_price_list:
			frappe.throw(_("Selling Price List not set in POS Profile {0}").format(pos_profile))
		if not pos_profile_doc.company:
			frappe.throw(_("Company not set in POS Profile {0}").format(pos_profile))

		# Get item doc
		item_doc = frappe.get_cached_doc("Item", item_code)

		# Check if item is allowed for sales
		if not item_doc.is_sales_item:
			frappe.throw(_("Item {0} is not allowed for sales").format(item_code))

		# Prepare item dict for get_item_detail
		item = {
			"item_code": item_code,
			"has_batch_no": item_doc.has_batch_no or 0,
			"has_serial_no": item_doc.has_serial_no or 0,
			"is_stock_item": item_doc.is_stock_item or 0,
			"pos_profile": pos_profile,
		}

		# Include UOM from barcode if available
		if barcode_uom:
			item["uom"] = barcode_uom

		# Get item details
		item_details = get_item_detail(
			item=json.dumps(item),
			warehouse=pos_profile_doc.warehouse,
			price_list=pos_profile_doc.selling_price_list,
			company=pos_profile_doc.company,
		)

		# Ensure warehouse is set on the response (needed for cart/invoice)
		item_details["warehouse"] = pos_profile_doc.warehouse

		# Build uom_prices map (same pattern as get_items)
		uom_prices = {}
		if pos_profile_doc.selling_price_list:
			ItemPrice = DocType("Item Price")
			prices = (
				frappe.qb.from_(ItemPrice)
				.select(ItemPrice.uom, ItemPrice.price_list_rate)
				.where(ItemPrice.item_code == item_code)
				.where(ItemPrice.price_list == pos_profile_doc.selling_price_list)
				.run(as_dict=True)
			)
			for p in prices:
				if p["uom"]:
					uom_prices[p["uom"]] = p["price_list_rate"]

		item_details["uom_prices"] = uom_prices

		# Apply resolved barcode data (weighted/priced) to the item details
		if resolved_barcode_data:
			from pos_next.services.barcode import compute_resolved_item_data

			resolved_item_data = compute_resolved_item_data(
				resolved_barcode_data,
				item=item_details,
			)
			if resolved_item_data:
				item_details.update(resolved_item_data)

		return item_details
	except Exception as e:
		frappe.log_error(frappe.get_traceback(), "Search by Barcode Error")
		frappe.throw(_("Error searching by barcode: {0}").format(str(e)))


@frappe.whitelist()
def get_item_stock(item_code, warehouse):
	"""Get real-time stock for item"""
	try:
		# Get both quantities in a single query (performance optimization)
		bin_data = (
			frappe.db.get_value(
				"Bin",
				{"item_code": item_code, "warehouse": warehouse},
				["actual_qty", "reserved_qty"],
				as_dict=True,
			)
			or {}
		)

		stock_qty = flt(bin_data.get("actual_qty", 0))
		reserved_qty = flt(bin_data.get("reserved_qty", 0))

		return {
			"item_code": item_code,
			"warehouse": warehouse,
			"stock_qty": stock_qty,
			"reserved_qty": reserved_qty,
			"available_qty": stock_qty - reserved_qty,
		}
	except Exception as e:
		frappe.log_error(frappe.get_traceback(), "Get Item Stock Error")
		frappe.throw(_("Error fetching item stock: {0}").format(str(e)))


@frappe.whitelist()
def get_batch_serial_details(item_code, warehouse):
	"""Get batch/serial number details"""
	try:
		# Get both flags in a single query (performance optimization)
		item_flags = (
			frappe.db.get_value("Item", item_code, ["has_batch_no", "has_serial_no"], as_dict=True) or {}
		)

		has_batch_no = item_flags.get("has_batch_no")
		has_serial_no = item_flags.get("has_serial_no")

		result = {
			"item_code": item_code,
			"has_batch_no": has_batch_no,
			"has_serial_no": has_serial_no,
			"batches": [],
			"serial_nos": [],
		}

		if has_batch_no:
			# Get available batches using Query Builder
			Batch = DocType("Batch")
			batches = (
				frappe.qb.from_(Batch)
				.select(Batch.name.as_("batch_no"), Batch.batch_qty.as_("qty"), Batch.expiry_date)
				.where(Batch.item == item_code)
				.where(Batch.batch_qty > 0)
				.orderby(Batch.expiry_date)
				.orderby(Batch.creation)
				.run(as_dict=True)
			)
			result["batches"] = batches

		if has_serial_no:
			# Get available serial numbers using Query Builder
			SerialNo = DocType("Serial No")
			serial_nos = (
				frappe.qb.from_(SerialNo)
				.select(SerialNo.name.as_("serial_no"), SerialNo.warehouse)
				.where(SerialNo.item_code == item_code)
				.where(SerialNo.warehouse == warehouse)
				.where(SerialNo.status == "Active")
				.orderby(SerialNo.creation)
				.run(as_dict=True)
			)
			result["serial_nos"] = serial_nos

		return result
	except Exception as e:
		frappe.log_error(frappe.get_traceback(), "Get Batch/Serial Details Error")
		frappe.throw(_("Error fetching batch/serial details: {0}").format(str(e)))


@frappe.whitelist()
def get_item_variants(template_item, pos_profile):
	"""Get all variants for a template item with prices and stock"""
	try:
		pos_profile_doc = frappe.get_cached_doc("POS Profile", pos_profile)

		# Get all variants of this template using Query Builder for Frappe 16 compatibility
		# Apply company filter: show variants for specific company + global variants (empty company)
		Item = DocType("Item")
		select_fields = [
			Item.name.as_("item_code"),
			Item.item_name,
			Item.stock_uom,
			Item.image,
			Item.is_stock_item,
			Item.has_batch_no,
			Item.has_serial_no,
			Item.item_group,
			Item.brand,
			Item.variant_of,
		]
		if frappe.db and frappe.db.has_column("Item", "custom_allow_pos_rate_edit"):
			select_fields.append(Item.custom_allow_pos_rate_edit)
		query = (
			frappe.qb.from_(Item)
			.select(*select_fields)
			.where(Item.variant_of == template_item)
			.where(Item.disabled == 0)
			.where(Item.is_sales_item == 1)
		)

		variants = query.run(as_dict=True)

		# If no variants found, return empty with helpful message
		if not variants:
			frappe.msgprint(
				_(f"No variants created for template item '{template_item}'. Please create variants first.")
			)
			return []

		# Get UOMs for all variants using Query Builder
		variant_codes = [v["item_code"] for v in variants]
		uom_map = {}
		if variant_codes:
			UOMConversion = DocType("UOM Conversion Detail")
			uoms = (
				frappe.qb.from_(UOMConversion)
				.select(UOMConversion.parent, UOMConversion.uom, UOMConversion.conversion_factor)
				.where(UOMConversion.parent.isin(variant_codes))
				.orderby(UOMConversion.parent)
				.orderby(UOMConversion.idx)
				.run(as_dict=True)
			)
			for uom in uoms:
				if uom["parent"] not in uom_map:
					uom_map[uom["parent"]] = []
				uom_map[uom["parent"]].append(
					{"uom": uom["uom"], "conversion_factor": uom["conversion_factor"]}
				)

		# Get all UOM-specific prices for variants using Query Builder
		uom_prices_map = {}
		if variant_codes:
			ItemPrice = DocType("Item Price")
			prices = (
				frappe.qb.from_(ItemPrice)
				.select(ItemPrice.item_code, ItemPrice.uom, ItemPrice.price_list_rate)
				.where(ItemPrice.item_code.isin(variant_codes))
				.where(ItemPrice.price_list == pos_profile_doc.selling_price_list)
				.orderby(ItemPrice.item_code)
				.orderby(ItemPrice.uom)
				.run(as_dict=True)
			)
			for price in prices:
				if price["item_code"] not in uom_prices_map:
					uom_prices_map[price["item_code"]] = {}
				uom_prices_map[price["item_code"]][price["uom"]] = price["price_list_rate"]

		# Get all variant attributes in a single query (performance optimization)
		attributes_map = {}
		attr_order_map = {}
		if variant_codes:
			attributes = frappe.get_all(
				"Item Variant Attribute",
				filters={"parent": ["in", variant_codes]},
				fields=["parent", "attribute", "attribute_value"],
			)
			attr_names = list({a["attribute"] for a in attributes if a.get("attribute")})
			if attr_names:
				attr_val_rows = frappe.get_all(
					"Item Attribute Value",
					filters={"parent": ["in", attr_names]},
					fields=["parent", "attribute_value", "idx"],
				)
				for avr in attr_val_rows:
					attr_order_map[(avr["parent"], avr["attribute_value"])] = avr["idx"] or 999

			for attr in attributes:
				if attr["parent"] not in attributes_map:
					attributes_map[attr["parent"]] = {}
				attributes_map[attr["parent"]][attr["attribute"]] = attr["attribute_value"]

		# Batch resolve warehouse and stock per variant (respects Item Default / Item Group Default)
		item_wh_map, wh_name_map, stock_map, other_stock_map, _reserved_map = (
			_resolve_item_warehouses_and_stock(
				variants,
				company=pos_profile_doc.company,
				default_warehouse=pos_profile_doc.warehouse,
			)
		)

		# Enrich each variant with attributes, price, stock, and UOMs
		for variant in variants:
			v_code = variant["item_code"]
			# Get variant attributes from preloaded map
			variant["attributes"] = attributes_map.get(v_code, {})

			# Get price from preloaded map (check stock UOM first, then UOM-less price, then any UOM)
			variant_prices = uom_prices_map.get(v_code, {})
			price = (
				variant_prices.get(variant["stock_uom"])
				or variant_prices.get(None)
				or variant_prices.get("")
			)
			if not price and variant_prices:
				# Fallback to first available price if stock UOM price not found
				price = next(iter(variant_prices.values()), None)
			if not price and template_item:
				tpl_price = frappe.db.get_value(
					"Item Price",
					{
						"item_code": template_item,
						"price_list": pos_profile_doc.selling_price_list,
						"selling": 1,
					},
					"price_list_rate",
				)
				if tpl_price:
					price = tpl_price
			variant["rate"] = flt(price or 0)
			variant["price_list_rate"] = variant["rate"]
			variant["uom"] = variant["stock_uom"]
			variant["price_uom"] = variant["stock_uom"]
			variant["conversion_factor"] = 1

			# Get stock from resolved stock map
			variant["actual_qty"] = stock_map.get(v_code, 0)
			variant["other_qty"] = other_stock_map.get(v_code, 0)

			# Add effective warehouse
			eff_wh = item_wh_map.get(v_code) or pos_profile_doc.warehouse
			variant["warehouse"] = eff_wh
			variant["warehouse_name"] = wh_name_map.get(eff_wh, eff_wh)

			# Add UOMs (exclude stock UOM to avoid duplicates)
			all_uoms = uom_map.get(v_code, [])
			variant["item_uoms"] = [uom for uom in all_uoms if uom["uom"] != variant["stock_uom"]]

			# Add UOM-specific prices
			variant["uom_prices"] = variant_prices

		# Sort variants by Item Attribute Value idx so attributes appear in configured order
		if attr_order_map:
			def _variant_sort_key(v):
				attrs = v.get("attributes") or {}
				orders = [attr_order_map.get((k, val), 999) for k, val in attrs.items()]
				return (orders or [999], v.get("item_code") or "")

			variants.sort(key=_variant_sort_key)

		return variants
	except Exception as e:
		frappe.log_error(frappe.get_traceback(), "Get Item Variants Error")
		frappe.throw(_("Error fetching item variants: {0}").format(str(e)))


def _get_item_group_with_descendants(item_group):
	"""Get an item group and all its descendants using nested set model."""
	if not item_group:
		return []

	cache_key = f"item_group_descendants:{item_group}"
	cached = frappe.cache().get_value(cache_key)
	if cached is not None:
		return cached

	ItemGroup = DocType("Item Group")
	group_data = (
		frappe.qb.from_(ItemGroup)
		.select(ItemGroup.lft, ItemGroup.rgt, ItemGroup.is_group)
		.where(ItemGroup.name == item_group)
		.run(as_dict=True)
	)

	if not group_data:
		result = [item_group]
	else:
		group = group_data[0]
		if not group.is_group:
			result = [item_group]
		else:
			descendants = (
				frappe.qb.from_(ItemGroup)
				.select(ItemGroup.name)
				.where(ItemGroup.lft > group.lft)
				.where(ItemGroup.rgt < group.rgt)
				.run(pluck="name")
			)
			result = [item_group, *list(descendants)]

	frappe.cache().set_value(cache_key, result, expires_in_sec=300)
	return result


def _get_pos_profile_configured_brands(pos_profile):
	"""Get distinct brand names configured on the POS Profile (child table only).

	This is the single source of truth for profile-specific brand configuration and is
	used by both:

	- `_get_allowed_profile_brands` (to restrict item queries)
	- `get_brands` (to build the filter list shown in the UI)

	The function is cached per profile to avoid repeated DB hits across calls.
	"""
	cache_key = f"pos_profile_brands_raw:{pos_profile}"
	cached = frappe.cache().get_value(cache_key)
	if cached is not None:
		return cached

	POSBrandsDetail = DocType("POS Brands Detail")
	configured = (
		frappe.qb.from_(POSBrandsDetail)
		.select(POSBrandsDetail.brand)
		.distinct()
		.where(POSBrandsDetail.parent == pos_profile)
		.orderby(POSBrandsDetail.brand)
		.run(pluck="brand")
	)

	# Store even empty list so we only ever hit the DB once per profile per cache TTL
	frappe.cache().set_value(cache_key, configured, expires_in_sec=300)
	return configured or []


def _get_allowed_profile_brands(pos_profile):
	"""Return list of brands that should be enforced in item queries for this profile.

	Behaviour:
	- If the POS Profile has brands configured in the child table, return that list.
	- If no brands are configured, return an empty list so that item queries remain
	  unrestricted by brand (see `get_brands` for UI fallback behaviour).
	"""
	return _get_pos_profile_configured_brands(pos_profile)


def _get_pos_profile_allowed_item_groups(pos_profile_doc):
	"""Return the item groups (with descendants) authorised for a POS Profile.

	Empty list means the profile imposes no group restriction.
	"""
	cache_key = f"pos_profile_allowed_item_groups:{pos_profile_doc.name}"
	cached = frappe.cache().get_value(cache_key)
	if cached is not None:
		return cached

	result = list(
		dict.fromkeys(
			descendant_group
			for profile_group_row in pos_profile_doc.get("item_groups", [])
			for descendant_group in _get_item_group_with_descendants(profile_group_row.item_group)
		)
	)
	frappe.cache().set_value(cache_key, result, expires_in_sec=300)
	return result


def _resolve_effective_stock_filter(pos_profile_doc, stock_filter=None) -> str:
	"""Resolve effective stock filter ('all' | 'in_stock' | 'out_of_stock').

	Explicit caller filter ('all', 'in_stock', 'out_of_stock') always wins;
	when omitted (None/''), falls back to POS Profile.hide_unavailable_items.
	"""
	sf = (stock_filter or "").strip().lower()
	if sf in ("all", "in_stock", "out_of_stock"):
		return sf
	return "in_stock" if getattr(pos_profile_doc, "hide_unavailable_items", 0) else "all"


def _build_item_base_conditions(
	pos_profile_doc,
	item_group=None,
	brand=None,
	exclude_variants=True,
	exclude_templates=False,
	hide_unavailable=False,
	warehouse=None,
	stock_filter=None,
):
	"""Build base SQL conditions for POS item search with hierarchical item group support.

	Returns:
		tuple: (conditions, params, extra_joins)
			- conditions: list of WHERE clause strings
			- params: list of params in SQL order (JOIN params first, then WHERE params)
			- extra_joins: SQL JOIN string to insert before WHERE (empty string if none)
	"""
	conditions = [
		"i.disabled = 0",
		"i.is_sales_item = 1",
	]
	if exclude_variants:
		conditions.append("IFNULL(i.variant_of, '') = ''")
	if exclude_templates:
		conditions.append("i.has_variants = 0")

	where_params = []

	allowed_item_groups = _get_pos_profile_allowed_item_groups(pos_profile_doc)

	if item_group:
		# Intersect explicit request with profile scope so a caller cannot reach
		# items outside the profile's authorised groups.
		requested_groups = _get_item_group_with_descendants(item_group)
		if allowed_item_groups:
			allowed_set = set(allowed_item_groups)
			effective_groups = [g for g in requested_groups if g in allowed_set]
		else:
			effective_groups = requested_groups
	else:
		effective_groups = allowed_item_groups

	if effective_groups:
		placeholders = ", ".join(["%s"] * len(effective_groups))
		conditions.append(f"i.item_group IN ({placeholders})")
		where_params.extend(effective_groups)
	elif item_group:
		# Requested group is outside the profile's authorised scope → match nothing.
		conditions.append("i.item_group IN (NULL)")

	allowed_brands = _get_allowed_profile_brands(pos_profile_doc.name)
	if allowed_brands:
		placeholders = ", ".join(["%s"] * len(allowed_brands))
		conditions.append(f"i.brand IN ({placeholders})")
		where_params.extend(allowed_brands)

	if brand:
		conditions.append("i.brand = %s")
		where_params.append(brand)

	extra_joins = ""
	join_params = []

	effective_sf = (
		(stock_filter or "").strip().lower()
		if (stock_filter or "").strip().lower() in ("all", "in_stock", "out_of_stock")
		else ("in_stock" if hide_unavailable else "all")
	)

	if effective_sf in ("in_stock", "out_of_stock") and warehouse:
		warehouses = [warehouse]
		if frappe.db.get_value("Warehouse", warehouse, "is_group"):
			warehouses = frappe.db.get_descendants("Warehouse", warehouse) or [warehouse]
		elif "fábrica" in warehouse.lower() or "fabrica" in warehouse.lower():
			factory_whs = frappe.get_all(
				"Warehouse",
				filters={
					"company": pos_profile_doc.company,
					"disabled": 0,
					"is_group": 0,
					"name": ["like", "%Fábrica%"],
				},
				pluck="name",
			)
			if factory_whs:
				warehouses = list(set(warehouses + factory_whs))

		wh_placeholders = ", ".join(["%s"] * len(warehouses))
		if effective_sf == "in_stock":
			conditions.append(
				f"""(
					i.is_stock_item = 0
					OR (i.has_variants = 0 AND EXISTS (
						SELECT 1 FROM `tabBin` b_sf
						WHERE b_sf.item_code = i.name
						  AND b_sf.warehouse IN ({wh_placeholders})
						  AND b_sf.actual_qty > 0
					))
					OR (i.has_variants = 1 AND EXISTS (
						SELECT 1 FROM `tabItem` iv
						INNER JOIN `tabBin` bv ON bv.item_code = iv.name
						WHERE iv.variant_of = i.name AND iv.disabled = 0
						  AND bv.warehouse IN ({wh_placeholders})
						  AND bv.actual_qty > 0
					))
				)"""
			)
			where_params.extend(warehouses)
			where_params.extend(warehouses)
		elif effective_sf == "out_of_stock":
			conditions.append(
				f"""(
					i.is_stock_item = 1
					AND (
						(i.has_variants = 0 AND NOT EXISTS (
							SELECT 1 FROM `tabBin` b_sf
							WHERE b_sf.item_code = i.name
							  AND b_sf.warehouse IN ({wh_placeholders})
							  AND b_sf.actual_qty > 0
						))
						OR (i.has_variants = 1 AND NOT EXISTS (
							SELECT 1 FROM `tabItem` iv
							INNER JOIN `tabBin` bv ON bv.item_code = iv.name
							WHERE iv.variant_of = i.name AND iv.disabled = 0
							  AND bv.warehouse IN ({wh_placeholders})
							  AND bv.actual_qty > 0
						))
					)
				)"""
			)
			where_params.extend(warehouses)
			where_params.extend(warehouses)

	# Merge: join params come before WHERE params to match SQL placeholder order
	return conditions, join_params + where_params, extra_joins


def _calculate_bundle_availability_bulk(bundle_codes, warehouse):
	"""
	Calculate Product Bundle availability in bulk with component-based calculation.

	This function determines how many complete bundles can be assembled based on
	available component stock. It uses available_qty (actual - reserved) to prevent
	overselling and supports group warehouses for hierarchical stock tracking.

	Product Bundle Availability Logic:
	=====================================
	A bundle's availability is limited by its MOST CONSTRAINED component.

	Example:
		Bundle: "Laptop Combo"
		Components:
			- Laptop (need 1) → available: 50 units → can make 50 bundles
			- Mouse (need 1) → available: 30 units → can make 30 bundles ← LIMITING
			- Keyboard (need 1) → available: 100 units → can make 100 bundles

		Result: Bundle availability = 30 (limited by Mouse stock)

	Stock Calculation:
	==================
	Uses AVAILABLE quantity (actual_qty - reserved_qty) instead of actual_qty
	to prevent overselling when items are reserved in other pending orders.

	Performance Optimization:
	=========================
	- Single bulk query for all bundle components
	- Single bulk query for all component stock levels
	- Handles multiple bundles simultaneously
	- Supports group warehouses (auto-expands to child warehouses)

	Group Warehouse Support:
	========================
	If warehouse is a group warehouse, automatically includes stock from all
	child warehouses in the calculation. This provides accurate availability
	across multiple storage locations.

	Args:
		bundle_codes (list): List of bundle item codes to check
		warehouse (str): Warehouse name (supports group warehouses)

	Returns:
		dict: Mapping of bundle_code -> available_quantity
			  Example: {"BUNDLE-001": 30, "BUNDLE-002": 15}
			  Returns empty dict if no bundles or warehouse not provided

	Example Usage:
		>>> bundles = ["LAPTOP-COMBO", "DESKTOP-BUNDLE"]
		>>> availability = _calculate_bundle_availability_bulk(bundles, "Stores - WH")
		>>> print(availability)
		{"LAPTOP-COMBO": 30, "DESKTOP-BUNDLE": 15}

	Database Queries:
		1. Fetch all bundle components (1 query for all bundles)
		2. Fetch stock for all components (1 query for all items)
		Total: 2 queries regardless of number of bundles

	Edge Cases:
		- No bundles: Returns {}
		- No warehouse: Returns {}
		- Component with 0 stock: Bundle availability = 0
		- Component not in stock table: Treated as 0 availability
		- Group warehouse with no children: Falls back to warehouse itself
	"""
	# ===========================================================================
	# GUARD CLAUSE: Validate inputs
	# ===========================================================================
	if not bundle_codes or not warehouse:
		return {}

	# ===========================================================================
	# STEP 1: Fetch Bundle Component Definitions
	# ===========================================================================
	# Query all bundle definitions and their components in a single query.
	# This is more efficient than querying each bundle separately.
	#
	# Example Result:
	# [
	#   {"bundle_code": "LAPTOP-COMBO", "component_code": "LAPTOP", "required_qty": 1},
	#   {"bundle_code": "LAPTOP-COMBO", "component_code": "MOUSE", "required_qty": 1},
	#   {"bundle_code": "LAPTOP-COMBO", "component_code": "KEYBOARD", "required_qty": 1}
	# ]
	pb = DocType("Product Bundle")
	pbi = DocType("Product Bundle Item")

	bundle_components = (
		frappe.qb.from_(pb)
		.inner_join(pbi)
		.on(pbi.parent == pb.name)
		.select(
			pb.new_item_code.as_("bundle_code"),
			pbi.item_code.as_("component_code"),
			pbi.qty.as_("required_qty"),
		)
		.where(pb.new_item_code.isin(bundle_codes))
		.run(as_dict=True)
	)

	if not bundle_components:
		# No bundle definitions found - items are not configured as bundles
		return {}

	# ===========================================================================
	# STEP 2: Extract Unique Component Codes
	# ===========================================================================
	# Get all unique component item codes needed across all bundles.
	# This allows us to fetch stock for all components in a single query.
	#
	# Example: {"LAPTOP", "MOUSE", "KEYBOARD", "MONITOR", "CABLE"}
	component_codes = list(set(c["component_code"] for c in bundle_components))

	# ===========================================================================
	# STEP 3: Resolve Warehouse Hierarchy (Group Warehouse Support)
	# ===========================================================================
	# If the warehouse is a group warehouse, expand to include all child warehouses.
	# This provides accurate stock availability across multiple storage locations.
	#
	# Example:
	#   Input: "Main Store" (group warehouse)
	#   Output: ["Main Store - A", "Main Store - B", "Main Store - C"]
	warehouses = [warehouse]
	if frappe.db.get_value("Warehouse", warehouse, "is_group"):
		child_warehouses = frappe.db.get_descendants("Warehouse", warehouse)
		# Fallback to original warehouse if no children found
		warehouses = child_warehouses or [warehouse]

	# ===========================================================================
	# STEP 4: Fetch Stock Availability for All Components (Bulk Query)
	# ===========================================================================
	# Query stock for all component items across all warehouses in ONE query.
	# Uses available_qty (actual - reserved) to prevent overselling.
	#
	# Performance: Single query handles all components regardless of count
	# Formula: available_qty = actual_qty - reserved_qty
	#
	# Example Result:
	# [
	#   {"item_code": "LAPTOP", "available_qty": 50.0},
	#   {"item_code": "MOUSE", "available_qty": 30.0},
	#   {"item_code": "KEYBOARD", "available_qty": 100.0}
	# ]
	bin = DocType("Bin")

	component_stock = (
		frappe.qb.from_(bin)
		.select(bin.item_code, fn.Coalesce(fn.Sum(bin.actual_qty - bin.reserved_qty), 0).as_("available_qty"))
		.where(bin.item_code.isin(component_codes))
		.where(bin.warehouse.isin(warehouses))
		.groupby(bin.item_code)
		.run(as_dict=True)
	)

	# Build fast lookup map: item_code -> available_qty
	# Components not in map are treated as having 0 stock
	component_stock_map = {row["item_code"]: flt(row["available_qty"]) for row in component_stock}

	# ===========================================================================
	# STEP 5: Calculate Bundle Availability (Limited by Most Constrained Component)
	# ===========================================================================
	# For each bundle, determine how many complete bundles can be made based on
	# component availability. The bundle quantity is limited by whichever
	# component can make the FEWEST bundles.
	#
	# Formula: possible_bundles = floor(available_qty / required_qty)
	# Final: bundle_qty = min(possible_bundles across all components)
	#
	# Example:
	#   LAPTOP-COMBO components:
	#     - LAPTOP (need 1): 50 available → 50 possible bundles
	#     - MOUSE (need 1): 30 available → 30 possible bundles ← LIMITING FACTOR
	#     - KEYBOARD (need 1): 100 available → 100 possible bundles
	#   Result: LAPTOP-COMBO availability = 30 (limited by MOUSE)
	bundle_availability = {}
	for comp in bundle_components:
		bundle_code = comp["bundle_code"]
		available = component_stock_map.get(comp["component_code"], 0)
		required = flt(comp["required_qty"])

		if required > 0:
			# Calculate how many bundles this component can supply
			possible = int(available / required)

			# Update bundle availability with minimum across all components
			if bundle_code not in bundle_availability:
				# First component for this bundle
				bundle_availability[bundle_code] = possible
			else:
				# Subsequent components - take minimum (most constrained)
				bundle_availability[bundle_code] = min(bundle_availability[bundle_code], possible)

	return bundle_availability


def _get_bundle_warehouse_availability_bulk(bundle_codes, warehouses):
	"""
	Calculate Product Bundle availability across multiple warehouses efficiently.

	Args:
		bundle_codes (list): List of bundle item codes
		warehouses (list): List of warehouse dicts with 'name' key

	Returns:
		dict: Nested mapping of bundle_code -> warehouse_name -> available_qty
			  Example: {
				  "BUNDLE-001": {"Warehouse A": 30, "Warehouse B": 15},
				  "BUNDLE-002": {"Warehouse A": 10}
			  }
	"""
	if not bundle_codes or not warehouses:
		return {}

	warehouse_names = [w["name"] if isinstance(w, dict) else w for w in warehouses]

	# ===========================================================================
	# Fetch Bundle Component Definitions (once for all bundles)
	# ===========================================================================
	pb = DocType("Product Bundle")
	pbi = DocType("Product Bundle Item")

	bundle_components = (
		frappe.qb.from_(pb)
		.inner_join(pbi)
		.on(pbi.parent == pb.name)
		.select(
			pb.new_item_code.as_("bundle_code"),
			pbi.item_code.as_("component_code"),
			pbi.qty.as_("required_qty"),
		)
		.where(pb.new_item_code.isin(bundle_codes))
		.run(as_dict=True)
	)

	if not bundle_components:
		return {}

	component_codes = list(set(c["component_code"] for c in bundle_components))
	warehouse_resolution_map = {}
	all_resolved_warehouses = set()

	for wh_name in warehouse_names:
		resolved = [wh_name]
		if frappe.db.get_value("Warehouse", wh_name, "is_group"):
			children = frappe.db.get_descendants("Warehouse", wh_name)
			if children:
				resolved = children
		warehouse_resolution_map[wh_name] = resolved
		all_resolved_warehouses.update(resolved)

	# ===========================================================================
	# Fetch Component Stock Across All Warehouses (single bulk query)
	# ===========================================================================
	bin = DocType("Bin")

	component_stock_data = (
		frappe.qb.from_(bin)
		.select(
			bin.item_code,
			bin.warehouse,
			fn.Coalesce(fn.Sum(bin.actual_qty - bin.reserved_qty), 0).as_("available_qty"),
		)
		.where(bin.item_code.isin(component_codes))
		.where(bin.warehouse.isin(list(all_resolved_warehouses)))
		.groupby(bin.item_code, bin.warehouse)
		.run(as_dict=True)
	)

	# Build lookup: (item_code, warehouse) -> available_qty
	# For group warehouses, sum stock from all child warehouses
	component_stock_map = defaultdict(lambda: defaultdict(float))
	for row in component_stock_data:
		component_stock_map[row["item_code"]][row["warehouse"]] = flt(row["available_qty"])

	# ===========================================================================
	# Calculate Bundle Availability Per Warehouse
	# ===========================================================================
	# For each bundle and each warehouse, calculate availability
	# Availability = min(floor(component_available / component_required)) across all components
	result = defaultdict(dict)

	# Group components by bundle (build once, reuse for all warehouses)
	bundles_map = defaultdict(list)
	for comp in bundle_components:
		bundles_map[comp["bundle_code"]].append(comp)

	# Calculate availability for each bundle in each warehouse
	for wh_name in warehouse_names:
		resolved_whs = warehouse_resolution_map[wh_name]

		for bundle_code, components in bundles_map.items():
			min_possible = None

			for comp in components:
				component_code = comp["component_code"]
				required_qty = flt(comp["required_qty"])

				if required_qty <= 0:
					continue

				# Sum stock across all resolved warehouses (for group warehouse support)
				total_available = sum(component_stock_map[component_code].get(wh, 0) for wh in resolved_whs)

				# Calculate how many bundles this component can supply
				possible = int(total_available / required_qty) if required_qty > 0 else 0

				# Track minimum (most constrained component)
				if min_possible is None:
					min_possible = possible
				else:
					min_possible = min(min_possible, possible)

			# Only include if bundle is available (min_possible > 0)
			if min_possible is not None and min_possible > 0:
				result[bundle_code][wh_name] = min_possible

	return dict(result)


def _filter_operational_warehouses(raw_warehouses, company=None, preferred_warehouses=None):
	"""
	Determine operational leaf warehouses strictly from relational database usage
	(zero hardcoded warehouse names):
	  1. Exclude Transit warehouses via standard `warehouse_type != "Transit"`.
	  2. Keep warehouses referenced in `preferred_warehouses`, active `POS Profile`,
	     `Item Default`, or `Bin` inventory records.
	  3. Fall back to `Stock Settings.default_warehouse` or all non-Transit leaf
	     warehouses on freshly initialized companies with no operational records yet.
	"""
	if not raw_warehouses:
		return []

	non_transit = [w for w in raw_warehouses if (w.get("warehouse_type") or "") != "Transit"]
	if not non_transit:
		return []

	candidate_names = [w.get("name") for w in non_transit if w.get("name")]
	if not candidate_names:
		return non_transit

	keep_names = {w for w in (preferred_warehouses or []) if w}

	pf_filters = {"disabled": 0}
	if company:
		pf_filters["company"] = company
	for pf_wh in frappe.get_all("POS Profile", filters=pf_filters, pluck="warehouse"):
		if pf_wh:
			keep_names.add(pf_wh)

	id_whs = frappe.get_all(
		"Item Default",
		filters={"default_warehouse": ["in", candidate_names]},
		pluck="default_warehouse",
		distinct=True,
	)
	keep_names.update(id_whs or [])

	bin_whs = frappe.get_all(
		"Bin",
		filters={"warehouse": ["in", candidate_names]},
		pluck="warehouse",
		distinct=True,
	)
	keep_names.update(bin_whs or [])

	filtered = [w for w in non_transit if w.get("name") in keep_names]
	if filtered:
		return filtered

	default_stock_wh = frappe.db.get_single_value("Stock Settings", "default_warehouse")
	if default_stock_wh:
		fallback = [w for w in non_transit if w.get("name") == default_stock_wh]
		if fallback:
			return fallback

	return non_transit


def _is_factory_warehouse(warehouse_name):
	wh_lower = (warehouse_name or "").lower()
	return not wh_lower or "fábrica" in wh_lower or "fabrica" in wh_lower


def _resolve_item_warehouses_and_stock(
	items_or_codes, company=None, default_warehouse=None, return_variant_meta=False
):
	"""
	Resolve each item's effective warehouse and calculate Bin quantities.
	When default_warehouse is a factory warehouse (or empty), each item uses its
	configured Item Default / Item Group Default warehouse for the company if present.
	"""
	if not items_or_codes:
		return ({}, {}, {}, {}, {}, {}) if return_variant_meta else ({}, {}, {}, {}, {})

	if isinstance(items_or_codes[0], dict):
		item_codes = [i["item_code"] for i in items_or_codes if i.get("item_code")]
		item_group_by_code = {
			i["item_code"]: i.get("item_group") for i in items_or_codes if i.get("item_code")
		}
	else:
		item_codes = [c for c in items_or_codes if c]
		item_group_by_code = {}

	if not item_codes:
		return ({}, {}, {}, {}, {}, {}) if return_variant_meta else ({}, {}, {}, {}, {})

	if not company and default_warehouse:
		company = frappe.db.get_value("Warehouse", default_warehouse, "company")

	item_wh_map = {}
	if _is_factory_warehouse(default_warehouse):
		id_filters = {"parent": ["in", item_codes], "parenttype": "Item"}
		if company:
			id_filters["company"] = company
		item_defaults = frappe.get_all(
			"Item Default",
			filters=id_filters,
			fields=["parent", "default_warehouse"],
		)
		for row in item_defaults:
			if row.default_warehouse:
				item_wh_map[row.parent] = row.default_warehouse

		missing_codes = [c for c in item_codes if c not in item_wh_map]
		if missing_codes:
			if not item_group_by_code:
				item_rows = frappe.get_all(
					"Item",
					filters={"name": ["in", missing_codes]},
					fields=["name", "item_group"],
				)
				item_group_by_code = {r.name: r.item_group for r in item_rows}
			groups = list({item_group_by_code.get(c) for c in missing_codes if item_group_by_code.get(c)})
			if groups:
				ig_filters = {"parent": ["in", groups], "parenttype": "Item Group"}
				if company:
					ig_filters["company"] = company
				ig_defaults = frappe.get_all(
					"Item Default",
					filters=ig_filters,
					fields=["parent", "default_warehouse"],
				)
				group_wh_map = {r.parent: r.default_warehouse for r in ig_defaults if r.default_warehouse}
				for c in missing_codes:
					grp = item_group_by_code.get(c)
					if grp and grp in group_wh_map:
						item_wh_map[c] = group_wh_map[grp]

	for c in item_codes:
		if not item_wh_map.get(c):
			item_wh_map[c] = default_warehouse

	wh_filters = {"disabled": 0, "is_group": 0}
	if company:
		wh_filters["company"] = company
	raw_warehouses = frappe.get_all(
		"Warehouse",
		filters=wh_filters,
		fields=["name", "warehouse_name", "warehouse_type"],
	)
	active_warehouses = _filter_operational_warehouses(
		raw_warehouses,
		company=company,
		preferred_warehouses=[default_warehouse] if default_warehouse else None,
	)
	wh_name_map = {w.name: (w.warehouse_name or w.name) for w in raw_warehouses}
	active_wh_names = [w.name for w in active_warehouses]

	query_wh_names = set(active_wh_names)
	expanded_wh_map = {}
	for wh in set(item_wh_map.values()):
		if not wh:
			continue
		if frappe.db.get_value("Warehouse", wh, "is_group"):
			desc = frappe.db.get_descendants("Warehouse", wh) or [wh]
			expanded_wh_map[wh] = set(desc)
			query_wh_names.update(desc)
		else:
			expanded_wh_map[wh] = {wh}
			query_wh_names.add(wh)
		if wh not in wh_name_map:
			wh_name_map[wh] = frappe.db.get_value("Warehouse", wh, "warehouse_name") or wh

	stock_map = defaultdict(float)
	reserved_map = defaultdict(float)
	other_stock_map = defaultdict(float)
	variant_meta_map = {}

	# Detect template items (has_variants=1) for both dict and string-code callers
	if isinstance(items_or_codes[0], dict):
		template_codes = [
			i["item_code"] for i in items_or_codes if i.get("item_code") and i.get("has_variants")
		]
	else:
		template_codes = frappe.get_all(
			"Item",
			filters={"name": ["in", item_codes], "has_variants": 1},
			pluck="name",
		)

	variant_rows = []
	if template_codes:
		for tpl_code in template_codes:
			variant_meta_map[tpl_code] = {"variants_total": 0, "variants_in_stock": 0}
		variant_rows = frappe.get_all(
			"Item",
			filters={"variant_of": ["in", template_codes], "disabled": 0, "is_sales_item": 1},
			fields=["name", "variant_of", "item_group"],
		)
		for vr in variant_rows:
			tpl_code = vr["variant_of"]
			if tpl_code in variant_meta_map:
				variant_meta_map[tpl_code]["variants_total"] += 1

	if query_wh_names:
		Bin = DocType("Bin")
		bin_rows = (
			frappe.qb.from_(Bin)
			.select(Bin.item_code, Bin.warehouse, Bin.actual_qty, Bin.reserved_qty)
			.where(Bin.item_code.isin(item_codes))
			.where(Bin.warehouse.isin(list(query_wh_names)))
			.run(as_dict=True)
		)
		active_wh_set = set(active_wh_names)
		for row in bin_rows:
			ic = row["item_code"]
			wh = row["warehouse"]
			eff_wh = item_wh_map.get(ic) or default_warehouse
			eff_set = expanded_wh_map.get(eff_wh, {eff_wh} if eff_wh else set())
			if wh in eff_set:
				stock_map[ic] += flt(row["actual_qty"])
				reserved_map[ic] += flt(row["reserved_qty"])
			elif wh in active_wh_set:
				other_stock_map[ic] += flt(row["actual_qty"])

		# Aggregate positive sellable variant stock per variant into parent template items
		if variant_rows:
			v_to_tpl = {r["name"]: r["variant_of"] for r in variant_rows}
			v_codes = list(v_to_tpl.keys())

			v_custom_wh = {}
			if _is_factory_warehouse(default_warehouse):
				v_id_filters = {"parent": ["in", v_codes], "parenttype": "Item"}
				if company:
					v_id_filters["company"] = company
				for vd in frappe.get_all(
					"Item Default",
					filters=v_id_filters,
					fields=["parent", "default_warehouse"],
				):
					if vd.default_warehouse:
						v_custom_wh[vd.parent] = vd.default_warehouse
						if vd.default_warehouse not in expanded_wh_map:
							if frappe.db.get_value("Warehouse", vd.default_warehouse, "is_group"):
								desc = frappe.db.get_descendants("Warehouse", vd.default_warehouse) or [
									vd.default_warehouse
								]
								expanded_wh_map[vd.default_warehouse] = set(desc)
								query_wh_names.update(desc)
							else:
								expanded_wh_map[vd.default_warehouse] = {vd.default_warehouse}
								query_wh_names.add(vd.default_warehouse)

			v_bins = (
				frappe.qb.from_(Bin)
				.select(Bin.item_code, Bin.warehouse, Bin.actual_qty, Bin.reserved_qty)
				.where(Bin.item_code.isin(v_codes))
				.where(Bin.warehouse.isin(list(query_wh_names)))
				.run(as_dict=True)
			)
			v_eff_qty = defaultdict(float)
			v_eff_res = defaultdict(float)
			v_other_qty = defaultdict(float)

			for row in v_bins:
				vc = row["item_code"]
				tpl_code = v_to_tpl.get(vc)
				if not tpl_code:
					continue
				wh = row["warehouse"]
				eff_wh = v_custom_wh.get(vc) or item_wh_map.get(tpl_code) or default_warehouse
				eff_set = expanded_wh_map.get(eff_wh, {eff_wh} if eff_wh else set())
				if wh in eff_set:
					v_eff_qty[vc] += flt(row["actual_qty"])
					v_eff_res[vc] += flt(row["reserved_qty"])
				elif wh in active_wh_set:
					v_other_qty[vc] += flt(row["actual_qty"])

			for vc, tpl_code in v_to_tpl.items():
				pos_qty = max(0.0, v_eff_qty.get(vc, 0.0))
				pos_res = max(0.0, v_eff_res.get(vc, 0.0))
				pos_other = max(0.0, v_other_qty.get(vc, 0.0))
				if pos_qty > 0:
					stock_map[tpl_code] += pos_qty
					if tpl_code in variant_meta_map:
						variant_meta_map[tpl_code]["variants_in_stock"] += 1
				if pos_res > 0:
					reserved_map[tpl_code] += pos_res
				if pos_other > 0:
					other_stock_map[tpl_code] += pos_other

	if return_variant_meta:
		return (
			item_wh_map,
			wh_name_map,
			dict(stock_map),
			dict(other_stock_map),
			dict(reserved_map),
			variant_meta_map,
		)
	return item_wh_map, wh_name_map, dict(stock_map), dict(other_stock_map), dict(reserved_map)


def _get_supplier_part_nos_map(item_codes):
	"""Return mapping of item_code -> space-joined distinct supplier_part_no strings."""
	if not item_codes:
		return {}

	rows = frappe.get_all(
		"Item Supplier",
		filters={"parent": ["in", item_codes], "supplier_part_no": ["is", "set"]},
		fields=["parent", "supplier_part_no"],
	)
	grouped = defaultdict(list)
	for row in rows:
		part_no = (row.get("supplier_part_no") or "").strip()
		if part_no and part_no not in grouped[row.parent]:
			grouped[row.parent].append(part_no)
	return {parent: " ".join(parts) for parent, parts in grouped.items()}


@frappe.whitelist()
def get_items(
	pos_profile,
	search_term=None,
	item_group=None,
	start=0,
	limit=20,
	include_variants=0,
	show_variants_as_items=0,
	brand=None,
	stock_filter=None,
):
	"""Get items for POS with stock, price, and tax details.

	Filter behaviour:
	- You may filter by either ``item_group`` (with hierarchical descendants) OR ``brand``.
	- Providing BOTH ``item_group`` and ``brand`` in the same request is not allowed and will raise a validation error.
	  This matches the POS frontend behaviour where these filters are mutually exclusive.
	"""
	# Enforce the same mutual exclusivity as the frontend:
	# brand filter and item_group filter cannot be used together.
	if item_group and brand:
		frappe.throw(
			_("You can filter by either Item Group or Brand, not both at the same time."),
		)

	try:
		pos_profile_doc = frappe.get_cached_doc("POS Profile", pos_profile)

		# Try to resolve weighted/priced barcodes if barcode_resolver is available
		resolved_barcode_data = None
		effective_search_term = search_term
		if search_term and len(search_term.strip().split()) == 1:
			from pos_next.services.barcode import resolve_barcode

			resolved_barcode_data = resolve_barcode(search_term.strip(), pos_profile)
			if resolved_barcode_data and resolved_barcode_data.get("item_barcode"):
				# Use the extracted item barcode for searching
				effective_search_term = resolved_barcode_data["item_barcode"]

		# FILTERING LOGIC:
		# When show_variants_as_items=1: Variants shown directly in grid, templates excluded
		# When show_variants_as_items=0 (default): Templates shown, variants hidden from browse

		# Build base conditions
		show_variants_mode = int(show_variants_as_items)
		if show_variants_mode:
			exclude_variants = False
			exclude_templates = True
		else:
			exclude_variants = not int(include_variants)
			exclude_templates = False
		hide_unavailable = getattr(pos_profile_doc, "hide_unavailable_items", 0)
		effective_sf = _resolve_effective_stock_filter(pos_profile_doc, stock_filter)
		conditions, params, extra_joins = _build_item_base_conditions(
			pos_profile_doc,
			item_group,
			brand,
			exclude_variants=exclude_variants,
			exclude_templates=exclude_templates,
			hide_unavailable=hide_unavailable,
			warehouse=pos_profile_doc.warehouse,
			stock_filter=effective_sf,
		)

		# Build column list with table alias
		has_custom_medida = bool(frappe.db and frappe.db.has_column("Item", "custom_medida"))
		item_columns = get_item_result_columns()
		# For GROUP BY, extract just the column name (before " as " if present)
		group_by_columns = get_item_group_by_columns()
		medida_order = ", i.custom_medida ASC" if has_custom_medida else ""
		medida_search = ", ' ', COALESCE(i.custom_medida, '')" if has_custom_medida else ""

		# Add search conditions if search term provided
		if effective_search_term and effective_search_term.strip():
			# Split search term into words for fuzzy matching
			search_words = [word.strip() for word in effective_search_term.split() if word.strip()]

			# Word-order independent: all words must appear somewhere in item fields or supplier part numbers
			search_text = f"CONCAT(COALESCE(i.name, ''), ' ', COALESCE(i.item_name, ''), ' ', COALESCE(i.item_group, ''), ' ', COALESCE(i.description, ''){medida_search})"
			per_word_clause = (
				f"({search_text} LIKE %s OR EXISTS (SELECT 1 FROM `tabItem Supplier` isup "
				f"WHERE isup.parent = i.name AND isup.supplier_part_no LIKE %s))"
			)
			word_conditions = " AND ".join([per_word_clause] * len(search_words))

			# Also match if barcode contains the search term
			barcode_condition = "ib.barcode = %s"

			# Combine: match item fields/supplier code OR match barcode
			conditions.append(f"(({word_conditions}) OR {barcode_condition})")
			params.extend([p for word in search_words for p in (f"%{word}%", f"%{word}%")])
			params.append(effective_search_term)  # For barcode matching

			# Relevance scoring with case-insensitive comparison
			# Exact barcode match gets highest priority, use MAX() for grouping
			prefix_pattern = f"{effective_search_term}%"
			relevance = """
				MAX(CASE
					WHEN ib.barcode = %s THEN 1500
					WHEN ib.barcode LIKE %s THEN 1200
					WHEN LOWER(i.item_name) = LOWER(%s) THEN 1000
					WHEN LOWER(i.name) = LOWER(%s) THEN 900
					WHEN EXISTS (
						SELECT 1 FROM `tabItem Supplier` isup
						WHERE isup.parent = i.name AND LOWER(isup.supplier_part_no) = LOWER(%s)
					) THEN 850
					WHEN LOWER(i.item_name) LIKE LOWER(%s) THEN 500
					WHEN LOWER(i.name) LIKE LOWER(%s) THEN 400
					WHEN EXISTS (
						SELECT 1 FROM `tabItem Supplier` isup
						WHERE isup.parent = i.name AND LOWER(isup.supplier_part_no) LIKE LOWER(%s)
					) THEN 380
					ELSE 100
				END)
			"""
			score_params = [
				effective_search_term,
				prefix_pattern,
				effective_search_term,
				effective_search_term,
				effective_search_term,
				prefix_pattern,
				prefix_pattern,
				prefix_pattern,
			]
			order_by = f"{relevance} DESC, i.item_group ASC, i.item_name ASC, i.name ASC{medida_order}"
		else:
			# No search term - simple ordering
			score_params = []
			order_by = f"i.item_group ASC, i.item_name ASC, i.name ASC{medida_order}"

		where_clause = " AND ".join(conditions)

		query = f"""
			SELECT {item_columns},
				GROUP_CONCAT(DISTINCT ib.barcode) as barcode,
				GROUP_CONCAT(DISTINCT ib.uom) as barcode_uoms
			FROM `tabItem` i
			LEFT JOIN `tabItem Barcode` ib ON ib.parent = i.name
			{extra_joins}
			WHERE {where_clause}
			GROUP BY {group_by_columns}
			ORDER BY {order_by}
			LIMIT %s OFFSET %s
		"""

		all_params = params + score_params + [int(limit), int(start)]
		items = frappe.db.sql(query, tuple(all_params), as_dict=1)

		# Prepare maps for enrichment
		item_codes = [item["item_code"] for item in items]
		conversion_map = defaultdict(dict)  # parent -> {uom: factor}
		uom_map = {}  # parent -> [ {uom, conversion_factor}, ... ]
		uom_prices_map = {}  # item_code -> {uom: price_list_rate}
		supplier_part_nos_map = _get_supplier_part_nos_map(item_codes)

		# UOM conversions (both list & map for quick lookup)
		if item_codes:
			conversions = frappe.get_all(
				"UOM Conversion Detail",
				filters={"parent": ["in", item_codes]},
				fields=["parent", "uom", "conversion_factor"],
			)
			for row in conversions:
				# build list
				uom_map.setdefault(row.parent, []).append(
					{"uom": row.uom, "conversion_factor": row.conversion_factor}
				)
				# build fast lookup
				if row.uom:
					conversion_map[row.parent][row.uom] = row.conversion_factor

		# UOM-specific prices - batch query ALL prices for all items using Query Builder
		if item_codes:
			ItemPrice = DocType("Item Price")
			prices = (
				frappe.qb.from_(ItemPrice)
				.select(ItemPrice.item_code, ItemPrice.uom, ItemPrice.price_list_rate)
				.where(ItemPrice.item_code.isin(item_codes))
				.where(ItemPrice.price_list == pos_profile_doc.selling_price_list)
				.orderby(ItemPrice.item_code)
				.orderby(ItemPrice.uom)
				.run(as_dict=True)
			)
			for price in prices:
				uom_prices_map.setdefault(price["item_code"], {})[price["uom"]] = price["price_list_rate"]

		# Batch query stock and effective warehouse per item
		(
			item_wh_map,
			wh_name_map,
			stock_map,
			other_stock_map,
			_reserved_map,
			variant_meta_map,
		) = _resolve_item_warehouses_and_stock(
			items,
			company=pos_profile_doc.company,
			default_warehouse=pos_profile_doc.warehouse,
			return_variant_meta=True,
		)

		# ===================================================================
		# PRODUCT BUNDLE AVAILABILITY: Calculate bundle stock (bulk optimized)
		# ===================================================================
		# Product Bundles are "virtual" items assembled from component items.
		# Unlike regular stock items, bundles don't have direct stock entries.
		# Instead, availability is calculated from component stock levels.
		#
		# Example:
		#   Bundle: "Office Starter Kit"
		#   Components:
		#     - Desk (need 1, have 10) → can make 10 bundles
		#     - Chair (need 2, have 15) → can make 7 bundles ← LIMITING
		#     - Lamp (need 1, have 20) → can make 20 bundles
		#   Result: Bundle availability = 7 (limited by chairs)
		#
		# Performance: Single bulk calculation for ALL bundles (not per-item)
		# This is done BEFORE the item enrichment loop for efficiency.
		bundle_availability_map = {}
		if item_codes and pos_profile_doc.warehouse:
			# Bulk calculate availability for all items (bundles auto-detected)
			bundle_availability_map = _calculate_bundle_availability_bulk(
				item_codes, pos_profile_doc.warehouse
			)
		elif item_codes and not pos_profile_doc.warehouse:
			# Warning: Bundles require warehouse for component stock lookup
			# Without warehouse, bundles will show as unavailable (qty = 0)
			has_bundles = frappe.db.exists("Product Bundle", {"new_item_code": ["in", item_codes]})
			if has_bundles:
				frappe.log_error(
					"POS Profile missing warehouse - Product Bundles will show as unavailable",
					"Bundle Availability Warning",
				)

		# Variant attributes (only when variants are included)
		attributes_map = {}
		if not exclude_variants:
			variant_codes = [item["item_code"] for item in items if item.get("variant_of")]
			if variant_codes:
				attributes = frappe.get_all(
					"Item Variant Attribute",
					filters={"parent": ["in", variant_codes]},
					fields=["parent", "attribute", "attribute_value"],
				)
				for attr in attributes:
					attributes_map.setdefault(attr["parent"], {})[attr["attribute"]] = attr["attribute_value"]

		# Enrich items with price, stock, barcode, and UOM data
		for item in items:
			stock_uom = item.get("stock_uom")

			# Use pre-loaded price map instead of per-item queries
			price_row = None
			item_prices = uom_prices_map.get(item["item_code"], {})

			# 1) Try price explicitly for stock UOM (preferred)
			if stock_uom and stock_uom in item_prices:
				price_row = {"price_list_rate": item_prices[stock_uom], "uom": stock_uom}

			# 2) If not found, try any price for the item (and capture its UOM)
			elif item_prices:
				# Get first available price
				first_uom = next(iter(item_prices.keys()))
				price_row = {"price_list_rate": item_prices[first_uom], "uom": first_uom}

			# 3) If still not found and it's a template, derive min variant price
			derived_price = None
			if not price_row and item.get("has_variants"):
				ItemPrice = DocType("Item Price")
				Item = DocType("Item")
				variant_prices = (
					frappe.qb.from_(ItemPrice)
					.inner_join(Item)
					.on(Item.name == ItemPrice.item_code)
					.select(fn.Min(ItemPrice.price_list_rate).as_("min_price"))
					.where(Item.variant_of == item["item_code"])
					.where(ItemPrice.price_list == pos_profile_doc.selling_price_list)
					.where(Item.disabled == 0)
					.run(as_dict=True)
				)
				derived_price = (
					variant_prices[0]["min_price"]
					if variant_prices and variant_prices[0].get("min_price")
					else None
				)

			# Finalize display price & display UOM
			display_rate = 0.0
			display_uom = stock_uom

			if price_row:
				raw_rate = flt(price_row.get("price_list_rate") or 0)
				price_uom = price_row.get("uom") or stock_uom
				if price_uom and stock_uom and price_uom != stock_uom:
					# convert to per-stock-UOM if possible
					cf = flt(conversion_map[item["item_code"]].get(price_uom) or 0)
					if cf:
						display_rate = raw_rate / cf
						display_uom = stock_uom
					else:
						# no conversion available: show as is (price UOM)
						display_rate = raw_rate
						display_uom = price_uom
				else:
					display_rate = raw_rate
					display_uom = stock_uom
			elif derived_price is not None:
				display_rate = flt(derived_price)
				display_uom = stock_uom

			item["rate"] = display_rate
			item["price_list_rate"] = display_rate
			item["uom"] = display_uom
			item["price_uom"] = display_uom
			item["conversion_factor"] = 1
			item["price_list_rate_price_uom"] = display_rate

			# ===================================================================
			# STOCK QUANTITY ASSIGNMENT: Stock Items vs Product Bundles
			# ===================================================================
			# Stock items: Use actual_qty from Bin table (direct stock tracking)
			# Product Bundles: Use calculated availability from component stock
			#
			# Decision Logic:
			#   IF item.is_stock_item == 1:
			#     actual_qty = stock from Bin table (or 0 if not in stock)
			#   ELSE:
			#     actual_qty = bundle availability (or 0 if not a bundle)
			#
			# Example 1 - Stock Item (Laptop):
			#   is_stock_item = 1
			#   actual_qty = 50 (from Bin table)
			#
			# Example 2 - Product Bundle (Office Kit):
			#   is_stock_item = 0 (bundles are not stock items)
			#   actual_qty = 7 (calculated from components)
			#
			# Example 3 - Service Item (Consulting):
			#   is_stock_item = 0
			#   actual_qty = 0 (not a bundle, no stock tracking)
			item["actual_qty"] = (
				stock_map.get(item["item_code"], 0)
				if (item.get("is_stock_item") or item.get("has_variants"))
				else bundle_availability_map.get(item["item_code"], 0)
			)
			item["other_qty"] = (
				other_stock_map.get(item["item_code"], 0)
				if (item.get("is_stock_item") or item.get("has_variants"))
				else 0
			)
			if item.get("has_variants"):
				vmeta = variant_meta_map.get(item["item_code"]) or {}
				item["variants_total"] = int(vmeta.get("variants_total", 0))
				item["variants_in_stock"] = int(vmeta.get("variants_in_stock", 0))

			# ===================================================================
			# BUNDLE MARKER: Flag items that are Product Bundles
			# ===================================================================
			# Add is_bundle=True flag for frontend to identify bundle items.
			# This allows UI to show bundle-specific indicators and handle
			# bundle logic differently (e.g., show component details on click).
			#
			# Bundle Detection: If item_code exists in bundle_availability_map,
			# it means a Product Bundle definition exists for this item.
			if item["item_code"] in bundle_availability_map:
				item["is_bundle"] = True

			# Add effective warehouse and display name to item (needed for stock validation and card badge)
			eff_wh = item_wh_map.get(item["item_code"]) or pos_profile_doc.warehouse
			item["warehouse"] = eff_wh
			item["warehouse_name"] = wh_name_map.get(eff_wh, eff_wh)

			# Barcode
			# item["barcode"] = barcode_map.get(item["item_code"], "")

			# Item UOMs (exclude stock UOM to avoid duplicates)
			all_uoms = uom_map.get(item["item_code"], []) or []
			item["item_uoms"] = [u for u in all_uoms if u.get("uom") != stock_uom]

			# UOM-specific prices map for frontend selector
			item["uom_prices"] = uom_prices_map.get(item["item_code"], {})
			item["supplier_part_nos"] = supplier_part_nos_map.get(item["item_code"], "")

			# Variant attributes
			if item.get("variant_of") and item["item_code"] in attributes_map:
				item["attributes"] = attributes_map[item["item_code"]]

		# Apply resolved barcode data (weighted/priced) to the first matching item
		if resolved_barcode_data and items:
			from pos_next.services.barcode import compute_resolved_item_data

			resolved_item_data = compute_resolved_item_data(
				resolved_barcode_data,
				item=items[0],
			)
			if resolved_item_data:
				items[0].update(resolved_item_data)

		# Post-filter: apply stock_filter to product bundles
		# The SQL-level filter exempts non-stock items (is_stock_item=0) since they
		# have no Bin rows. Bundles are non-stock items whose availability is computed
		# from component stock.
		if bundle_availability_map:
			if effective_sf == "in_stock":
				items = [item for item in items if not item.get("is_bundle") or item.get("actual_qty", 0) > 0]
			elif effective_sf == "out_of_stock":
				items = [item for item in items if not item.get("is_bundle") or item.get("actual_qty", 0) <= 0]

		return items
	except Exception as e:
		frappe.log_error(frappe.get_traceback(), "Get Items Error")
		frappe.throw(_("Error fetching items: {0}").format(str(e)))


@frappe.whitelist()
def get_items_bulk(
	pos_profile,
	item_groups=None,
	start=0,
	limit=2000,
	include_variants=0,
	show_variants_as_items=0,
	stock_filter=None,
):
	"""
	Fetch items from multiple item groups in a SINGLE query.
	Eliminates N+1 problem where frontend was making one API call per group.

	Args:
		pos_profile: POS Profile name
		item_groups: JSON array of item group names (optional - if empty, fetch all)
		start: Offset for pagination (default 0)
		limit: Max items to return (default 2000)
		include_variants: If 1, include variant items (for offline caching)
		show_variants_as_items: If 1, show variants directly and exclude templates
	"""
	try:
		if isinstance(item_groups, str):
			item_groups = json.loads(item_groups) if item_groups else []

		pos_profile_doc = frappe.get_cached_doc("POS Profile", pos_profile)

		# Build base conditions using shared helper
		show_variants_mode = int(show_variants_as_items)
		if show_variants_mode:
			exclude_variants = False
			exclude_templates = True
		else:
			exclude_variants = not int(include_variants)
			exclude_templates = False
		hide_unavailable = getattr(pos_profile_doc, "hide_unavailable_items", 0)
		effective_sf = _resolve_effective_stock_filter(pos_profile_doc, stock_filter)
		conditions, params, extra_joins = _build_item_base_conditions(
			pos_profile_doc,
			exclude_variants=exclude_variants,
			exclude_templates=exclude_templates,
			hide_unavailable=hide_unavailable,
			warehouse=pos_profile_doc.warehouse,
			stock_filter=effective_sf,
		)

		if item_groups:
			# Expand all groups to include their descendants
			all_groups = set()
			for group in item_groups:
				all_groups.update(_get_item_group_with_descendants(group))

			placeholders = ", ".join(["%s"] * len(all_groups))
			conditions.append(f"i.item_group IN ({placeholders})")
			params.extend(all_groups)

		has_custom_medida = bool(frappe.db and frappe.db.has_column("Item", "custom_medida"))
		item_columns = get_item_result_columns()
		group_by_columns = get_item_group_by_columns()
		medida_order = ", i.custom_medida ASC" if has_custom_medida else ""

		where_clause = " AND ".join(conditions)
		query = f"""
			SELECT {item_columns},
				GROUP_CONCAT(DISTINCT ib.barcode) as barcode,
				GROUP_CONCAT(DISTINCT ib.uom) as barcode_uoms
			FROM `tabItem` i
			LEFT JOIN `tabItem Barcode` ib ON ib.parent = i.name
			{extra_joins}
			WHERE {where_clause}
			GROUP BY {group_by_columns}
			ORDER BY i.item_group ASC, i.item_name ASC, i.name ASC{medida_order}
			LIMIT %s OFFSET %s
		"""
		all_params = [*params, int(limit), int(start)]
		items = frappe.db.sql(query, tuple(all_params), as_dict=1)

		if not items:
			return []

		# Bulk enrichment (same as get_items)
		item_codes = [item["item_code"] for item in items]
		conversion_map = defaultdict(dict)
		uom_map = {}
		uom_prices_map = {}
		supplier_part_nos_map = _get_supplier_part_nos_map(item_codes)

		# UOM conversions
		if item_codes:
			conversions = frappe.get_all(
				"UOM Conversion Detail",
				filters={"parent": ["in", item_codes]},
				fields=["parent", "uom", "conversion_factor"],
			)
			for row in conversions:
				uom_map.setdefault(row.parent, []).append(
					{"uom": row.uom, "conversion_factor": row.conversion_factor}
				)
				if row.uom:
					conversion_map[row.parent][row.uom] = row.conversion_factor

		# Prices
		price_list = pos_profile_doc.selling_price_list
		if price_list and item_codes:
			ItemPrice = DocType("Item Price")
			prices = (
				frappe.qb.from_(ItemPrice)
				.select(ItemPrice.item_code, ItemPrice.uom, ItemPrice.price_list_rate)
				.where(ItemPrice.price_list == price_list)
				.where(ItemPrice.item_code.isin(item_codes))
				.where(ItemPrice.selling == 1)
				.run(as_dict=True)
			)
			for p in prices:
				uom_prices_map.setdefault(p.item_code, {})[p.uom] = flt(p.price_list_rate)

		# Stock & effective warehouse per item
		warehouse = pos_profile_doc.warehouse
		(
			item_wh_map,
			wh_name_map,
			stock_map,
			other_stock_map,
			_reserved_map,
			variant_meta_map,
		) = _resolve_item_warehouses_and_stock(
			items,
			company=pos_profile_doc.company,
			default_warehouse=warehouse,
			return_variant_meta=True,
		)

		# Bundle availability
		bundle_availability_map = {}
		if item_codes and warehouse:
			bundle_availability_map = _calculate_bundle_availability_bulk(item_codes, warehouse)

		# Variant attributes (only when variants are included)
		attributes_map = {}
		if not exclude_variants:
			variant_codes = [item["item_code"] for item in items if item.get("variant_of")]
			if variant_codes:
				attributes = frappe.get_all(
					"Item Variant Attribute",
					filters={"parent": ["in", variant_codes]},
					fields=["parent", "attribute", "attribute_value"],
				)
				for attr in attributes:
					attributes_map.setdefault(attr["parent"], {})[attr["attribute"]] = attr["attribute_value"]

		# Enrich items
		for item in items:
			item_code = item["item_code"]
			stock_uom = item.get("stock_uom")

			# Price: prefer stock_uom, then None/empty UOM (Item Price without UOM)
			prices = uom_prices_map.get(item_code, {})
			rate_val = flt(prices.get(stock_uom) or prices.get(None) or prices.get("") or 0)
			if not rate_val and item.get("has_variants") and price_list:
				ItemPrice = DocType("Item Price")
				Item = DocType("Item")
				vp = (
					frappe.qb.from_(ItemPrice)
					.inner_join(Item)
					.on(Item.name == ItemPrice.item_code)
					.select(fn.Min(ItemPrice.price_list_rate).as_("min_price"))
					.where(Item.variant_of == item_code)
					.where(ItemPrice.price_list == price_list)
					.where(Item.disabled == 0)
					.run(as_dict=True)
				)
				if vp and vp[0].get("min_price"):
					rate_val = flt(vp[0]["min_price"])
			item["rate"] = rate_val
			item["price_list_rate"] = item["rate"]
			item["uom"] = stock_uom
			item["price_uom"] = stock_uom
			item["conversion_factor"] = 1
			item["price_list_rate_price_uom"] = item["rate"]

			# Stock: stock items and templates use Bin, bundles use component-based availability
			item["actual_qty"] = (
				stock_map.get(item_code, 0)
				if (item.get("is_stock_item") or item.get("has_variants"))
				else bundle_availability_map.get(item_code, 0)
			)
			item["other_qty"] = (
				other_stock_map.get(item_code, 0)
				if (item.get("is_stock_item") or item.get("has_variants"))
				else 0
			)
			if item.get("has_variants"):
				vmeta = variant_meta_map.get(item_code) or {}
				item["variants_total"] = int(vmeta.get("variants_total", 0))
				item["variants_in_stock"] = int(vmeta.get("variants_in_stock", 0))
			eff_wh = item_wh_map.get(item_code) or warehouse
			item["warehouse"] = eff_wh
			item["warehouse_name"] = wh_name_map.get(eff_wh, eff_wh)

			# Bundle marker
			if item_code in bundle_availability_map:
				item["is_bundle"] = True

			# UOMs
			all_uoms = uom_map.get(item_code, []) or []
			item["item_uoms"] = [u for u in all_uoms if u.get("uom") != stock_uom]
			item["uom_prices"] = prices
			item["supplier_part_nos"] = supplier_part_nos_map.get(item_code, "")

			# Variant attributes
			if item.get("variant_of") and item_code in attributes_map:
				item["attributes"] = attributes_map[item_code]

		# Post-filter: apply stock_filter to product bundles
		if bundle_availability_map:
			if effective_sf == "in_stock":
				items = [item for item in items if not item.get("is_bundle") or item.get("actual_qty", 0) > 0]
			elif effective_sf == "out_of_stock":
				items = [item for item in items if not item.get("is_bundle") or item.get("actual_qty", 0) <= 0]

		return items
	except Exception as e:
		frappe.log_error(frappe.get_traceback(), "Get Items Bulk Error")
		frappe.throw(_("Error fetching items: {0}").format(str(e)))


@frappe.whitelist()
def get_items_count(
	pos_profile,
	item_group=None,
	brand=None,
	include_variants=0,
	show_variants_as_items=0,
	stock_filter=None,
):
	"""
	Get total count of POS-eligible items for progress tracking and smart pagination.

	Uses the same filtering logic as get_items (via _build_item_base_conditions)
	to ensure consistent results. Lightweight — no enrichment, just COUNT.

	Args:
		pos_profile: POS Profile name
		item_group: Optional item group filter (expands to descendants)
		include_variants: If 1, include variant items in the count
		show_variants_as_items: If 1, count variants directly and exclude templates

	Returns:
		int: Total count of distinct matching items
	"""
	try:
		pos_profile_doc = frappe.get_cached_doc("POS Profile", pos_profile)
		show_variants_mode = int(show_variants_as_items)
		if show_variants_mode:
			exclude_variants = False
			exclude_templates = True
		else:
			exclude_variants = not int(include_variants)
			exclude_templates = False
		hide_unavailable = getattr(pos_profile_doc, "hide_unavailable_items", 0)
		effective_sf = _resolve_effective_stock_filter(pos_profile_doc, stock_filter)
		conditions, params, extra_joins = _build_item_base_conditions(
			pos_profile_doc,
			item_group,
			brand,
			exclude_variants=exclude_variants,
			exclude_templates=exclude_templates,
			hide_unavailable=hide_unavailable,
			warehouse=pos_profile_doc.warehouse,
			stock_filter=effective_sf,
		)

		where_clause = " AND ".join(conditions)
		query = f"""
			SELECT COUNT(DISTINCT i.name) as total
			FROM `tabItem` i
			{extra_joins}
			WHERE {where_clause}
		"""
		result = frappe.db.sql(query, tuple(params), as_dict=1)
		return result[0].total if result else 0
	except Exception as e:
		frappe.log_error(frappe.get_traceback(), "Get Items Count Error")
		frappe.throw(_("Error fetching items count: {0}").format(str(e)))


@frappe.whitelist()
def get_item_details(item_code, pos_profile, customer=None, qty=1, uom=None):
	"""Get detailed item info including price, tax, stock"""
	try:
		# Parse pos_profile if it's a JSON string
		if isinstance(pos_profile, str):
			try:
				pos_profile = json.loads(pos_profile)
			except (json.JSONDecodeError, ValueError):
				pass  # It's already a plain string

		# Ensure pos_profile is a string (handle dict or string input)
		if isinstance(pos_profile, dict):
			pos_profile = pos_profile.get("name") or pos_profile.get("pos_profile")

		if not pos_profile:
			frappe.throw(_("POS Profile is required"))

		pos_profile_doc = frappe.get_cached_doc("POS Profile", pos_profile)
		item_doc = frappe.get_cached_doc("Item", item_code)

		# Check if item is allowed for sales
		if not item_doc.is_sales_item:
			frappe.throw(_("Item {0} is not allowed for sales").format(item_code))

		# Prepare item dict
		item = {
			"item_code": item_code,
			"has_batch_no": item_doc.has_batch_no,
			"has_serial_no": item_doc.has_serial_no,
			"is_stock_item": item_doc.is_stock_item,
			"pos_profile": pos_profile,
			"qty": qty,
		}

		# Include UOM if provided to fetch correct price list rate
		if uom:
			item["uom"] = uom

		item_wh_map, _wh_names, _stocks, _others, _reserved = _resolve_item_warehouses_and_stock(
			[item_code],
			company=pos_profile_doc.company,
			default_warehouse=pos_profile_doc.warehouse,
		)
		eff_wh = item_wh_map.get(item_code) or pos_profile_doc.warehouse

		return get_item_detail(
			item=json.dumps(item),
			warehouse=eff_wh,
			price_list=pos_profile_doc.selling_price_list,
			company=pos_profile_doc.company,
		)
	except Exception as e:
		frappe.log_error(frappe.get_traceback(), "Get Item Details Error")
		frappe.throw(_("Error fetching item details: {0}").format(str(e)))


@frappe.whitelist()
def get_item_groups(pos_profile):
	"""Get item groups configured in POS Profile with hierarchy info for filtering."""
	cache_key = f"pos_item_groups:{pos_profile}"
	cached = frappe.cache().get_value(cache_key)
	if cached:
		return cached

	try:
		POSItemGroup = DocType("POS Item Group")
		ItemGroup = DocType("Item Group")

		configured_groups = (
			frappe.qb.from_(POSItemGroup)
			.select(POSItemGroup.item_group)
			.distinct()
			.where(POSItemGroup.parent == pos_profile)
			.orderby(POSItemGroup.item_group)
			.run(pluck="item_group")
		)

		if not configured_groups:
			boilerplate_groups = {
				"all item groups",
				"todos los grupos de artículos",
				"materia prima",
				"raw material",
				"servicios",
				"services",
				"sub-ensambles",
				"sub-ensamblajes",
				"sub assemblies",
				"consumibles",
				"consumible",
				"consumable",
				"productos",
				"products",
			}
			Item = DocType("Item")
			raw_groups = (
				frappe.qb.from_(Item)
				.select(Item.item_group.as_("item_group"))
				.distinct()
				.where(
					(Item.disabled == 0)
					& (Item.is_sales_item == 1)
					& (Item.has_variants == 0)
					& (Item.item_group.isnotnull())
					& (Item.item_group != "")
				)
				.orderby(Item.item_group)
				.run(as_dict=True)
			)
			result = [
				g for g in raw_groups if (g.get("item_group") or "").strip().lower() not in boilerplate_groups
			] or raw_groups
			frappe.cache().set_value(cache_key, result, expires_in_sec=300)
			return result

		result = []
		for group_name in configured_groups:
			descendants = _get_item_group_with_descendants(group_name)
			result.append(
				{
					"item_group": group_name,
					"is_group": len(descendants) > 1,
					"child_groups": descendants[1:] if len(descendants) > 1 else [],
				}
			)

		frappe.cache().set_value(cache_key, result, expires_in_sec=300)
		return result

	except Exception as e:
		frappe.log_error(frappe.get_traceback(), "Get Item Groups Error")
		frappe.throw(_("Error fetching item groups: {0}").format(str(e)))


@frappe.whitelist()
def get_brands(pos_profile):
	"""Get brands configured in POS Profile for filtering."""
	cache_key = f"pos_brands:{pos_profile}"
	cached = frappe.cache().get_value(cache_key)
	if cached:
		return cached

	try:
		# Reuse shared helper so profile brand configuration has a single source of truth
		configured_brands = _get_pos_profile_configured_brands(pos_profile)

		if not configured_brands:
			# No brands configured on the POS Profile → show all active brands
			# as filter options, while the actual item query remains
			# unrestricted by brand (since `_get_allowed_profile_brands`
			# will also see an empty list and skip brand conditions).
			Brand = DocType("Brand")
			result = (
				frappe.qb.from_(Brand).select(Brand.name.as_("brand")).orderby(Brand.name).run(as_dict=True)
			)
		else:
			result = [{"brand": brand_name} for brand_name in configured_brands]

		frappe.cache().set_value(cache_key, result, expires_in_sec=300)
		return result

	except Exception as e:
		frappe.log_error(frappe.get_traceback(), "Get Brands Error")
		frappe.throw(_("Error fetching brands: {0}").format(str(e)))


@frappe.whitelist()
def get_stock_quantities(item_codes, warehouse):
	"""
	Lightweight endpoint to get only stock quantities for specified items.
	Used for real-time stock updates after invoice submission.

	Args:
		item_codes: JSON string or list of item codes
		warehouse: Warehouse name

	Returns:
		List of dicts with item_code, warehouse, and actual_qty
	"""
	try:
		# Parse item_codes if it's a JSON string
		if isinstance(item_codes, str):
			try:
				item_codes = json.loads(item_codes)
			except (json.JSONDecodeError, ValueError):
				item_codes = [item_codes]

		if not item_codes or not warehouse:
			return []

		# Normalize input: accept any iterable, drop falsy values, keep order while deduplicating
		if not isinstance(item_codes, list | tuple | set):
			item_codes = [item_codes]

		normalized_codes = []
		seen = set()
		for code in item_codes:
			clean_code = (code or "").strip() if isinstance(code, str) else code
			if not clean_code or clean_code in seen:
				continue
			seen.add(clean_code)
			normalized_codes.append(clean_code)

		if not normalized_codes:
			return []

		# Auto-include parent template items so POS template cards refresh in real time
		parent_templates = frappe.get_all(
			"Item",
			filters={"name": ["in", normalized_codes], "variant_of": ["is", "set"]},
			pluck="variant_of",
		)
		for tpl_code in parent_templates:
			if tpl_code and tpl_code not in seen:
				seen.add(tpl_code)
				normalized_codes.append(tpl_code)

		(
			item_wh_map,
			wh_name_map,
			stock_map,
			other_map,
			reserved_map,
			variant_meta_map,
		) = _resolve_item_warehouses_and_stock(
			normalized_codes,
			default_warehouse=warehouse,
			return_variant_meta=True,
		)

		# Get bundle availability for non-stock items (bulk optimized)
		bundle_availability_map = _calculate_bundle_availability_bulk(normalized_codes, warehouse)

		# Return stock for all requested items (and affected parent templates)
		result = []
		for item_code in normalized_codes:
			eff_wh = item_wh_map.get(item_code) or warehouse
			if item_code in bundle_availability_map:
				actual_qty = flt(bundle_availability_map[item_code])
				reserved_qty = 0.0
				other_qty = 0.0
			else:
				actual_qty = flt(stock_map.get(item_code, 0.0))
				reserved_qty = flt(reserved_map.get(item_code, 0.0))
				other_qty = flt(other_map.get(item_code, 0.0))

			entry = {
				"item_code": item_code,
				"warehouse": eff_wh,
				"warehouse_name": wh_name_map.get(eff_wh, eff_wh),
				"actual_qty": actual_qty,
				"stock_qty": actual_qty,  # Alias for frontend convenience
				"other_qty": other_qty,
				"reserved_qty": reserved_qty,
				"available_qty": actual_qty - reserved_qty,
			}
			if item_code in variant_meta_map:
				entry["variants_total"] = int(variant_meta_map[item_code].get("variants_total", 0))
				entry["variants_in_stock"] = int(variant_meta_map[item_code].get("variants_in_stock", 0))
			result.append(entry)

		return result

	except Exception as e:
		frappe.log_error(frappe.get_traceback(), "Get Stock Quantities Error")
		frappe.throw(_("Error fetching stock quantities: {0}").format(str(e)))


# =============================================================================
# WAREHOUSE AVAILABILITY HELPERS
# =============================================================================


def _get_warehouse_display_name(warehouse_id, warehouse_map, fallback_company=None):
	"""
	Get display name for a warehouse with fallback logic.

	Fallback order:
	1. warehouse_name from cached map
	2. warehouse.name (ID) from cached map
	3. Fetch from DB if not in map (handles disabled/group warehouses)
	4. Use warehouse_id as last resort
	"""
	warehouse = warehouse_map.get(warehouse_id)
	if warehouse:
		return warehouse.warehouse_name or warehouse.name, warehouse.company

	# Fallback: fetch from DB if not in active warehouse map
	wh_details = frappe.db.get_value("Warehouse", warehouse_id, ["warehouse_name", "company"], as_dict=True)
	if wh_details:
		return wh_details.warehouse_name or warehouse_id, wh_details.company
	return warehouse_id, fallback_company or ""


def _build_stock_entry(
	warehouse_id, actual_qty, reserved_qty, warehouse_map, item_code=None, fallback_company=None
):
	"""
	Build a standardized stock entry dict with warehouse details.

	Returns:
		dict with warehouse, warehouse_name, actual_qty, reserved_qty, available_qty, company
		and optionally item_code if provided
	"""
	wh_name, wh_company = _get_warehouse_display_name(warehouse_id, warehouse_map, fallback_company)
	entry = {
		"warehouse": warehouse_id,
		"warehouse_name": wh_name,
		"actual_qty": flt(actual_qty),
		"reserved_qty": flt(reserved_qty),
		"available_qty": flt(actual_qty) - flt(reserved_qty),
		"company": wh_company,
	}
	if item_code:
		entry["item_code"] = item_code
	return entry


def _parse_item_codes_param(item_codes):
	"""
	Parse item_codes parameter from JSON string or list.
	Handles: JSON string, list, tuple, or single value.
	"""
	if isinstance(item_codes, str):
		try:
			item_codes = json.loads(item_codes)
		except (json.JSONDecodeError, ValueError):
			return [item_codes]
	return list(item_codes) if isinstance(item_codes, list | tuple) else [item_codes]


# =============================================================================
# WAREHOUSE AVAILABILITY API
# =============================================================================


@frappe.whitelist()
def get_item_warehouse_availability(
	item_code=None, item_codes=None, company=None, include_zero_stock=0, pos_profile=None
):
	"""
	Get stock availability for item(s) across all warehouses.
	Useful for showing cashiers where out-of-stock items are available.

	Handles:
	- Regular items: Shows stock in all warehouses
	- Item variants: Shows stock for the specific variant
	- Template items (has_variants): Shows combined stock of all variants
	- Product Bundles: Calculates availability based on component stock
	- Multiple items: Shows stock for each item separately

	Args:
		item_code: Single item code (backward compatible)
		item_codes: List of item codes (JSON string or list) - if provided, item_code is ignored
		company: Optional company filter

	Returns:
		List of warehouse stock entries:
		[{
			"item_code": str,      # Only present if item_codes provided
			"warehouse": str,
			"warehouse_name": str,
			"actual_qty": float,
			"reserved_qty": float,
			"available_qty": float,
			"company": str
		}]
	"""
	try:
		# ---------------------------------------------------------------------
		# STEP 1: Determine which items to check
		# ---------------------------------------------------------------------
		if item_codes:
			items_to_check = _parse_item_codes_param(item_codes)
			include_item_code = True
		elif item_code and item_code != "__ALL__":
			item_doc = frappe.get_cached_doc("Item", item_code)
			items_to_check = [item_code]
			# If template item, include all its variants
			if item_doc.has_variants:
				items_to_check += frappe.get_all(
					"Item", filters={"variant_of": item_code, "disabled": 0}, pluck="name"
				)
			include_item_code = False
		elif cint(include_zero_stock):
			items_to_check = []
			include_item_code = False
		else:
			frappe.throw(_("Either item_code or item_codes must be provided"))

		# Resolve POS Profile warehouse if provided
		profile_warehouse = None
		if pos_profile:
			profile_warehouse = frappe.db.get_value("POS Profile", pos_profile, "warehouse")
			if not company:
				company = frappe.db.get_value("POS Profile", pos_profile, "company")

		# ---------------------------------------------------------------------
		# STEP 2: Get active warehouses (non-disabled, non-group, non-boilerplate)
		# ---------------------------------------------------------------------
		wh_filters = {"disabled": 0, "is_group": 0}
		if company:
			wh_filters["company"] = company

		raw_warehouses = frappe.get_list(
			"Warehouse",
			filters=wh_filters,
			fields=["name", "warehouse_name", "company", "warehouse_type"],
			order_by="warehouse_name",
		)
		warehouses = _filter_operational_warehouses(
			raw_warehouses,
			company=company,
			preferred_warehouses=[profile_warehouse] if profile_warehouse else None,
		)
		if not warehouses:
			return []

		warehouse_map = {w.name: w for w in warehouses}
		warehouse_names = list(warehouse_map.keys())

		# If only requesting active warehouses list (e.g. item_code == "__ALL__")
		if not items_to_check and cint(include_zero_stock):
			return [
				_build_stock_entry(wh_name, 0, 0, warehouse_map, None, company)
				for wh_name in warehouse_names
			]

		# ---------------------------------------------------------------------
		# STEP 3: Separate Product Bundles from regular stock items
		# ---------------------------------------------------------------------
		bundle_set = set(
			frappe.get_all(
				"Product Bundle", filters={"new_item_code": ["in", items_to_check]}, pluck="new_item_code"
			)
			or []
		)
		regular_items = [i for i in items_to_check if i not in bundle_set]

		result = []

		# ---------------------------------------------------------------------
		# STEP 4: Query stock for regular items from Bin table
		# ---------------------------------------------------------------------
		if regular_items:
			bin_tbl = DocType("Bin")
			qty_condition = (
				fn.Sum(bin_tbl.actual_qty) != 0
				if cint(include_zero_stock)
				else fn.Sum(bin_tbl.actual_qty) > 0
			)
			query = (
				frappe.qb.from_(bin_tbl)
				.select(
					bin_tbl.warehouse,
					fn.Sum(bin_tbl.actual_qty).as_("actual_qty"),
					fn.Sum(bin_tbl.reserved_qty).as_("reserved_qty"),
				)
				.where(bin_tbl.item_code.isin(regular_items))
				.where(bin_tbl.warehouse.isin(warehouse_names))
				.having(qty_condition)
			)

			# Group by item_code too when multiple items requested
			if include_item_code:
				query = query.select(bin_tbl.item_code).groupby(bin_tbl.item_code, bin_tbl.warehouse)
			else:
				query = query.groupby(bin_tbl.warehouse)

			seen_warehouses = set()
			for stock in query.run(as_dict=True):
				seen_warehouses.add(stock.warehouse)
				result.append(
					_build_stock_entry(
						stock.warehouse,
						stock.actual_qty,
						stock.reserved_qty,
						warehouse_map,
						stock.get("item_code") if include_item_code else None,
						company,
					)
				)

			# When include_zero_stock is enabled for a single item, ensure the item's default warehouse
			# (or POS Profile's warehouse / first operational warehouse) is included even when stock is 0
			if cint(include_zero_stock) and not include_item_code:
				item_wh_map, _wh_names, _stocks, _others, _reserved = _resolve_item_warehouses_and_stock(
					regular_items[:1],
					company=company,
					default_warehouse=profile_warehouse,
				)
				preferred_wh = item_wh_map.get(regular_items[0]) if regular_items else profile_warehouse
				target_zero_whs = []
				if preferred_wh and preferred_wh in warehouse_map:
					target_zero_whs = [preferred_wh]
				elif profile_warehouse and profile_warehouse in warehouse_map:
					target_zero_whs = [profile_warehouse]
				elif not seen_warehouses and warehouse_names:
					target_zero_whs = [warehouse_names[0]]

				for wh_name in target_zero_whs:
					if wh_name not in seen_warehouses:
						result.append(
							_build_stock_entry(
								wh_name,
								0,
								0,
								warehouse_map,
								None,
								company,
							)
						)
				if preferred_wh:
					result.sort(key=lambda r: (0 if r.get("warehouse") == preferred_wh else 1, -flt(r.get("actual_qty"))))

		# ---------------------------------------------------------------------
		# STEP 5: Calculate availability for Product Bundles
		# Bundle availability = min(component_qty / required_qty) per warehouse
		# ---------------------------------------------------------------------
		if bundle_set:
			bundle_availability = _get_bundle_warehouse_availability_bulk(
				list(bundle_set), [{"name": w} for w in warehouse_names]
			)
			for bundle_code, wh_qtys in bundle_availability.items():
				for wh_name, qty in wh_qtys.items():
					if qty > 0:
						result.append(
							_build_stock_entry(
								wh_name,
								qty,
								0,
								warehouse_map,
								bundle_code if include_item_code else None,
								company,
							)
						)

		return result

	except Exception as e:
		frappe.log_error(frappe.get_traceback(), "Get Warehouse Availability Error")
		frappe.throw(_("Error fetching warehouse availability: {0}").format(str(e)))


@frappe.whitelist()
def get_product_bundle_availability(item_code, warehouse):
	"""
	Get Product Bundle availability with detailed component information.
	Uses available_qty (actual - reserved) to prevent overselling.

	Returns:
		{
			"available_qty": int,
			"components": [
				{
					"item_code": str,
					"item_name": str,
					"required_qty": float,
					"available_qty": float,
					"possible_bundles": int,
					"uom": str,
					"is_limiting": bool  # True if this component limits bundle qty
				}
			]
		}
	"""
	try:
		# Use bulk calculation for single bundle
		bundle_availability = _calculate_bundle_availability_bulk([item_code], warehouse)
		available_qty = bundle_availability.get(item_code, 0)

		# Get detailed component information with item names (single query with JOIN)
		components = frappe.db.sql(
			"""
			SELECT
				pbi.item_code,
				i.item_name,
				pbi.qty as required_qty,
				pbi.uom
			FROM `tabProduct Bundle Item` pbi
			INNER JOIN `tabItem` i ON i.name = pbi.item_code
			WHERE pbi.parent = %(bundle)s
			ORDER BY pbi.idx
		""",
			{"bundle": item_code},
			as_dict=1,
		)

		if not components:
			return {"available_qty": 0, "components": []}

		# Get warehouses (support group warehouses)
		warehouses = [warehouse]
		if frappe.db.get_value("Warehouse", warehouse, "is_group"):
			warehouses = frappe.db.get_descendants("Warehouse", warehouse) or [warehouse]

		# Get component stock (use available = actual - reserved)
		component_codes = [c["item_code"] for c in components]
		stock_data = frappe.db.sql(
			"""
			SELECT
				item_code,
				COALESCE(SUM(actual_qty - reserved_qty), 0) as available_qty
			FROM `tabBin`
			WHERE item_code IN %(items)s AND warehouse IN %(warehouses)s
			GROUP BY item_code
		""",
			{"items": component_codes, "warehouses": warehouses},
			as_dict=1,
		)

		component_stock_map = {row["item_code"]: flt(row["available_qty"]) for row in stock_data}

		# Build component details with limiting indicator
		component_details = []
		for comp in components:
			available = component_stock_map.get(comp["item_code"], 0)
			required = flt(comp["required_qty"])
			possible = int(available / required) if required > 0 else 0

			component_details.append(
				{
					"item_code": comp["item_code"],
					"item_name": comp["item_name"],
					"required_qty": required,
					"available_qty": available,
					"possible_bundles": possible,
					"uom": comp["uom"],
					"is_limiting": (possible == available_qty),  # Mark limiting component
				}
			)

		return {"available_qty": available_qty, "components": component_details}

	except Exception as e:
		frappe.log_error(frappe.get_traceback(), f"Bundle Availability Error: {item_code} in {warehouse}")
		frappe.throw(_("Error fetching bundle availability for {0}: {1}").format(item_code, str(e)))


@frappe.whitelist()
def get_batch_serial_data_for_items(item_codes, warehouse):
	"""
	Get batch and serial number data for multiple items (for offline caching).

	This endpoint is optimized for bulk fetching to enable offline batch/serial selection.
	Similar to how variants are cached for offline use.

	Args:
		item_codes (list|str): List of item codes or JSON string
		warehouse (str): Warehouse to fetch stock from

	Returns:
		dict: Mapping of item_code to batch/serial data
			{
				"ITEM-001": {
					"batch_no_data": [...],
					"serial_no_data": [...]
				},
				...
			}
	"""
	try:
		if isinstance(item_codes, str):
			item_codes = json.loads(item_codes)

		if not item_codes or not warehouse:
			return {}

		today = nowdate()
		result = {}

		# Get item details to check which items have batch/serial tracking
		Item = DocType("Item")
		items = (
			frappe.qb.from_(Item)
			.select(
				Item.name.as_("item_code"),
				Item.has_batch_no,
				Item.has_serial_no,
			)
			.where(Item.name.isin(item_codes))
			.run(as_dict=True)
		)

		items_map = {item["item_code"]: item for item in items}

		# Batch items - fetch all batches in bulk
		batch_items = [code for code in item_codes if items_map.get(code, {}).get("has_batch_no")]
		serial_items = [code for code in item_codes if items_map.get(code, {}).get("has_serial_no")]

		# Initialize result for all items
		for item_code in item_codes:
			result[item_code] = {
				"batch_no_data": [],
				"serial_no_data": [],
			}

		# Fetch batch data for batch-tracked items
		if batch_items:
			for item_code in batch_items:
				batch_list = get_batch_qty(warehouse=warehouse, item_code=item_code)
				if batch_list:
					for batch in batch_list:
						if batch.qty > 0 and batch.batch_no:
							batch_doc = frappe.get_cached_doc("Batch", batch.batch_no)
							is_not_expired = str(batch_doc.expiry_date) > str(
								today
							) or batch_doc.expiry_date in ["", None]
							is_enabled = batch_doc.disabled == 0

							if is_not_expired and is_enabled:
								result[item_code]["batch_no_data"].append(
									{
										"batch_no": batch.batch_no,
										"batch_qty": batch.qty,
										"expiry_date": str(batch_doc.expiry_date)
										if batch_doc.expiry_date
										else None,
										"manufacturing_date": str(batch_doc.manufacturing_date)
										if batch_doc.manufacturing_date
										else None,
									}
								)

		# Fetch serial data for serial-tracked items in bulk
		if serial_items:
			serials = frappe.get_all(
				"Serial No",
				filters={
					"item_code": ["in", serial_items],
					"status": "Active",
					"warehouse": warehouse,
				},
				fields=["name as serial_no", "item_code", "warehouse"],
			)

			# Group by item_code
			for serial in serials:
				result[serial["item_code"]]["serial_no_data"].append(
					{
						"serial_no": serial["serial_no"],
						"warehouse": serial["warehouse"],
					}
				)

		return result

	except Exception:
		frappe.log_error(frappe.get_traceback(), "Get Batch/Serial Data for Items Error")
		return {}


def _normalize_pos_profile_name(pos_profile):
	"""Ensure pos_profile is a plain string profile name even if passed as a dict or JSON object."""
	if isinstance(pos_profile, str):
		try:
			parsed = json.loads(pos_profile)
			if isinstance(parsed, dict):
				pos_profile = parsed.get("name") or parsed.get("pos_profile") or ""
		except (json.JSONDecodeError, ValueError):
			pass
	elif isinstance(pos_profile, dict):
		pos_profile = pos_profile.get("name") or pos_profile.get("pos_profile") or ""
	return (pos_profile or "").strip()


def _verify_pos_stock_permission(pos_profile: str | None = None):
	"""Validate dual lock (POS Settings allow_stock_entry + user role permission)."""
	pos_profile = _normalize_pos_profile_name(pos_profile)
	if pos_profile:
		allow_stock = frappe.db.get_value(
			"POS Settings", {"pos_profile": pos_profile, "enabled": 1}, "allow_stock_entry"
		)
		if allow_stock is not None and not cint(allow_stock):
			frappe.throw(
				_("El ingreso y ajuste de inventario está deshabilitado en la configuración de este Perfil POS."),
				frappe.PermissionError,
			)

	can_manage = bool(
		frappe.has_permission("Stock Entry", "create")
		or frappe.has_permission("Stock Entry", "write")
		or any(
			r in frappe.get_roles()
			for r in ("Stock User", "Stock Manager", "Sales Manager", "Nexus POS Manager", "System Manager")
		)
	)
	if not can_manage:
		frappe.throw(
			_("Tu rol de usuario no tiene permisos para registrar ni modificar movimientos de inventario."),
			frappe.PermissionError,
		)


def _resolve_stock_entry_type(purpose: str) -> str:
	"""Resolve the localized Stock Entry Type name for a given purpose."""
	se_type = frappe.db.get_value("Stock Entry Type", {"purpose": purpose}, "name")
	if se_type:
		return se_type
	return purpose


def _resolve_item_valuation_rate(item_code: str, warehouse: str) -> float:
	"""Resolve a positive valuation rate for Material Receipt so ERPNext never blocks on zero valuation."""
	bin_rate = flt(
		frappe.db.get_value("Bin", {"item_code": item_code, "warehouse": warehouse}, "valuation_rate")
	)
	if bin_rate > 0:
		return bin_rate

	item_fields = ["valuation_rate", "standard_rate"]
	if frappe.db.has_column("Item", "custom_costo_fabricacion"):
		item_fields.append("custom_costo_fabricacion")
	if frappe.db.has_column("Item", "custom_precio_venta"):
		item_fields.append("custom_precio_venta")

	item_vals = frappe.db.get_value("Item", item_code, item_fields, as_dict=True) or {}
	for field in ("custom_costo_fabricacion", "valuation_rate", "standard_rate", "custom_precio_venta"):
		val = flt(item_vals.get(field))
		if val > 0:
			return val

	price_rate = flt(frappe.db.get_value("Item Price", {"item_code": item_code, "selling": 1}, "price_list_rate"))
	if price_rate > 0:
		return price_rate

	return 0.0


def _expand_stock_updates_for_company_pos(stock_updates, item_codes, already_queried_warehouses, company):
	"""Append fresh stock snapshots for active POS Profile warehouses of the same company so external 'Otros' counts update live."""
	expanded = list(stock_updates or [])
	if not company or not item_codes:
		return expanded

	pos_warehouses = frappe.get_all(
		"POS Profile",
		filters={"disabled": 0, "company": company, "warehouse": ["is", "set"]},
		pluck="warehouse",
	)
	for pos_wh in pos_warehouses:
		if pos_wh and pos_wh not in already_queried_warehouses:
			expanded.extend(get_stock_quantities(item_codes, pos_wh))
	return expanded


@frappe.whitelist()
def create_pos_stock_entry(pos_profile, warehouse, items, entry_mode="add", remarks=None):
	"""
	Register an inventory receipt ('add') or physical count adjustment ('set') directly from POS.
	Creates and submits official Stock Entry document(s) in ERPNext and returns fresh Bin quantities.
	"""
	pos_profile = _normalize_pos_profile_name(pos_profile)
	_verify_pos_stock_permission(pos_profile)

	if not warehouse or not frappe.db.exists("Warehouse", warehouse):
		frappe.throw(_("Debe seleccionar un almacén válido."))

	if isinstance(items, str):
		items = json.loads(items)

	if not items or not isinstance(items, list):
		frappe.throw(_("Debe agregar al menos un producto."))

	company = (
		frappe.db.get_value("Warehouse", warehouse, "company")
		or frappe.db.get_value("POS Profile", pos_profile, "company")
	)
	if not company:
		frappe.throw(_("No se pudo determinar la compañía para el almacén seleccionado."))

	receipt_rows = []
	issue_rows = []
	affected_codes = []

	for row in items:
		item_code = (row.get("item_code") or "").strip()
		if not item_code or not frappe.db.exists("Item", item_code):
			continue

		raw_qty = flt(row.get("qty"))
		current_qty = flt(
			frappe.db.get_value("Bin", {"item_code": item_code, "warehouse": warehouse}, "actual_qty") or 0
		)
		stock_uom = frappe.db.get_value("Item", item_code, "stock_uom") or "Nos"
		val_rate = _resolve_item_valuation_rate(item_code, warehouse)

		if entry_mode == "set":
			if raw_qty < 0:
				frappe.throw(_("El stock físico para {0} no puede ser negativo.").format(item_code))
			diff = flt(raw_qty - current_qty)
			if abs(diff) < 0.0001:
				continue
			if diff > 0:
				receipt_rows.append(
					{
						"item_code": item_code,
						"qty": diff,
						"uom": stock_uom,
						"stock_uom": stock_uom,
						"conversion_factor": 1,
						"t_warehouse": warehouse,
						"basic_rate": val_rate,
						"allow_zero_valuation_rate": 1 if val_rate <= 0 else 0,
					}
				)
			else:
				issue_rows.append(
					{
						"item_code": item_code,
						"qty": abs(diff),
						"uom": stock_uom,
						"stock_uom": stock_uom,
						"conversion_factor": 1,
						"s_warehouse": warehouse,
						"allow_zero_valuation_rate": 1,
					}
				)
			affected_codes.append(item_code)
		elif entry_mode in ("subtract", "remove"):
			if raw_qty <= 0:
				frappe.throw(_("La cantidad a descontar para {0} debe ser mayor a cero.").format(item_code))
			if raw_qty > current_qty:
				frappe.throw(
					_("No puede descontar {0} unidades de {1} porque solo hay {2} en stock.").format(
						int(raw_qty), item_code, int(current_qty)
					)
				)
			issue_rows.append(
				{
					"item_code": item_code,
					"qty": raw_qty,
					"uom": stock_uom,
					"stock_uom": stock_uom,
					"conversion_factor": 1,
					"s_warehouse": warehouse,
					"allow_zero_valuation_rate": 1,
				}
			)
			affected_codes.append(item_code)
		else:
			if raw_qty <= 0:
				frappe.throw(_("La cantidad a ingresar para {0} debe ser mayor a cero.").format(item_code))
			receipt_rows.append(
				{
					"item_code": item_code,
					"qty": raw_qty,
					"uom": stock_uom,
					"stock_uom": stock_uom,
					"conversion_factor": 1,
					"t_warehouse": warehouse,
					"basic_rate": val_rate,
					"allow_zero_valuation_rate": 1 if val_rate <= 0 else 0,
				}
			)
			affected_codes.append(item_code)

	if not receipt_rows and not issue_rows:
		frappe.throw(_("No hay diferencias de stock para registrar."))

	clean_remarks = (remarks or "").strip()
	if entry_mode in ("subtract", "remove"):
		mode_label = "Salida / Descuento de Stock"
	elif entry_mode == "set":
		mode_label = "Ajuste de Conteo Físico"
	else:
		mode_label = "Ingreso de Inventario"
	full_remarks = f"[POS {mode_label}] {clean_remarks}" if clean_remarks else f"[POS {mode_label}] Registrado desde Punto de Venta ({pos_profile})"

	created_entries = []
	prev_ignore = getattr(frappe.flags, "ignore_permissions", False)
	frappe.flags.ignore_permissions = True
	try:
		for purpose, rows in (("Material Receipt", receipt_rows), ("Material Issue", issue_rows)):
			if not rows:
				continue
			se = frappe.new_doc("Stock Entry")
			se.company = company
			se.purpose = purpose
			se.stock_entry_type = _resolve_stock_entry_type(purpose)
			se.remarks = full_remarks
			for r in rows:
				se.append("items", r)
			se.flags.ignore_permissions = True
			se.flags.skip_pos_stock_realtime = True
			se.insert(ignore_permissions=True)
			se.flags.ignore_permissions = True
			se.flags.skip_pos_stock_realtime = True
			se.submit()
			created_entries.append(se.name)
	finally:
		frappe.flags.ignore_permissions = prev_ignore

	# Fetch updated stock quantities (including parent templates if variants were adjusted)
	unique_codes = list(set(affected_codes))
	updated_stock = get_stock_quantities(unique_codes, warehouse)
	realtime_updates = _expand_stock_updates_for_company_pos(updated_stock, unique_codes, {warehouse}, company)
	if realtime_updates:
		affected_whs = list({u.get("warehouse") or warehouse for u in realtime_updates})
		frappe.publish_realtime(
			event="pos_stock_update",
			message={
				"stock_entry": created_entries[0] if created_entries else None,
				"warehouses": affected_whs,
				"stock_updates": realtime_updates,
				"timestamp": frappe.utils.now(),
				"event_type": "stock_entry",
			},
			user=None,
			after_commit=True,
		)

	return {
		"success": True,
		"stock_entries": created_entries,
		"stock_entry": created_entries[0] if created_entries else None,
		"warehouse": warehouse,
		"updated_stock": updated_stock,
		"updated_bins": updated_stock,
		"message": _("Movimiento de inventario {0} registrado exitosamente.").format(", ".join(created_entries)),
	}


@frappe.whitelist()
def get_pos_stock_entries(pos_profile, warehouse=None, limit=30):
	"""Return recent Stock Entries (Material Receipt / Material Issue) for POS history and quick cancellation."""
	pos_profile = _normalize_pos_profile_name(pos_profile)
	if not pos_profile:
		return []

	company = frappe.db.get_value("POS Profile", pos_profile, "company")
	if not company:
		return []

	limit = min(max(cint(limit) or 30, 1), 100)

	entries = frappe.db.sql(
		"""
		SELECT
			se.name,
			se.purpose,
			se.stock_entry_type,
			se.posting_date,
			se.posting_time,
			se.docstatus,
			se.owner,
			se.remarks,
			u.full_name as owner_name
		FROM `tabStock Entry` se
		LEFT JOIN `tabUser` u ON u.name = se.owner
		WHERE se.company = %(company)s
			AND se.docstatus IN (1, 2)
			AND se.purpose IN ('Material Receipt', 'Material Issue')
		ORDER BY se.posting_date DESC, se.posting_time DESC, se.creation DESC
		LIMIT %(limit)s
		""",
		{"company": company, "limit": limit},
		as_dict=True,
	)

	if not entries:
		return []

	entry_names = [e.name for e in entries]
	items_rows = frappe.db.sql(
		"""
		SELECT
			 sed.parent,
			 sed.item_code,
			 sed.item_name,
			 sed.qty,
			 sed.uom,
			 sed.t_warehouse,
			 sed.s_warehouse,
			 w.warehouse_name
		FROM `tabStock Entry Detail` sed
		LEFT JOIN `tabWarehouse` w ON w.name = COALESCE(NULLIF(sed.t_warehouse, ''), sed.s_warehouse)
		WHERE sed.parent IN %(entry_names)s
		ORDER BY sed.parent, sed.idx
		""",
		{"entry_names": tuple(entry_names)},
		as_dict=True,
	)

	items_by_entry = {}
	for row in items_rows:
		wh = row.t_warehouse or row.s_warehouse or ""
		items_by_entry.setdefault(row.parent, []).append(
			{
				"item_code": row.item_code,
				"item_name": row.item_name or row.item_code,
				"qty": flt(row.qty),
				"uom": row.uom or "Und",
				"warehouse": wh,
				"warehouse_name": row.warehouse_name or wh,
				"direction": "in" if row.t_warehouse else "out",
			}
		)

	result = []
	for e in entries:
		e_items = items_by_entry.get(e.name, [])
		if warehouse and not any(i["warehouse"] == warehouse for i in e_items):
			continue
		e["items"] = e_items
		e["total_qty"] = sum(i["qty"] for i in e_items)
		e["warehouse_name"] = e_items[0]["warehouse_name"] if e_items else ""
		e["warehouse"] = e_items[0]["warehouse"] if e_items else ""
		result.append(e)

	return result


@frappe.whitelist()
def cancel_pos_stock_entry(stock_entry_name, reason, pos_profile=None):
	"""Cancel a submitted Stock Entry from POS and return updated Bin quantities."""
	_verify_pos_stock_permission(pos_profile)

	if not stock_entry_name or not frappe.db.exists("Stock Entry", stock_entry_name):
		frappe.throw(_("El registro de inventario {0} no existe.").format(stock_entry_name))

	clean_reason = (reason or "").strip()
	if not clean_reason:
		frappe.throw(_("Debe ingresar el motivo de la anulación."))

	se = frappe.get_doc("Stock Entry", stock_entry_name)
	if se.docstatus == 2:
		frappe.throw(_("Este movimiento de inventario ya se encuentra anulado."))
	if se.docstatus != 1:
		frappe.throw(_("Solo se pueden anular movimientos confirmados."))

	affected_pairs = set()
	for row in se.items:
		wh = row.t_warehouse or row.s_warehouse
		if row.item_code and wh:
			affected_pairs.add((row.item_code, wh))

	se.flags.ignore_permissions = True
	se.flags.skip_pos_stock_realtime = True
	se.cancel()
	se.add_comment(
		"Comment",
		_("Movimiento de inventario anulado desde POS por {0}. Motivo: {1}").format(
			frappe.session.user, clean_reason
		),
	)

	by_wh = defaultdict(set)
	all_codes = set()
	for code, wh in affected_pairs:
		by_wh[wh].add(code)
		all_codes.add(code)

	updated_stock = []
	for wh, codes in by_wh.items():
		updated_stock.extend(get_stock_quantities(list(codes), wh))

	realtime_updates = _expand_stock_updates_for_company_pos(
		updated_stock, list(all_codes), set(by_wh.keys()), se.company
	)
	if realtime_updates:
		affected_whs = list({u.get("warehouse") for u in realtime_updates if u.get("warehouse")})
		frappe.publish_realtime(
			event="pos_stock_update",
			message={
				"stock_entry": se.name,
				"warehouses": affected_whs,
				"stock_updates": realtime_updates,
				"timestamp": frappe.utils.now(),
				"event_type": "stock_entry_cancel",
			},
			user=None,
			after_commit=True,
		)

	return {
		"success": True,
		"stock_entry": se.name,
		"updated_stock": updated_stock,
		"updated_bins": updated_stock,
		"message": _("Movimiento {0} anulado exitosamente. El stock fue revertido.").format(se.name),
	}


# =============================================================================
# POS ITEM QUICK CREATE & EDIT (A PRUEBA DE ERRORES)
# =============================================================================


def _verify_pos_item_permission(pos_profile=None):
	"""Verify that POS Settings allows item management and the user has permission."""
	pos_profile = _normalize_pos_profile_name(pos_profile)
	if pos_profile:
		allow_mgmt = frappe.db.get_value(
			"POS Settings", {"pos_profile": pos_profile, "enabled": 1}, "allow_item_management"
		)
		if allow_mgmt is not None and not cint(allow_mgmt):
			frappe.throw(_("La creación y edición de productos está deshabilitada en los Ajustes del POS."))

	has_role_or_perm = (
		frappe.has_permission("Item", "create")
		or frappe.has_permission("Item", "write")
		or any(
			r in frappe.get_roles()
			for r in ("Stock User", "Stock Manager", "Sales Manager", "Nexus POS Manager", "System Manager")
		)
	)
	if not has_role_or_perm:
		frappe.throw(_("No tiene permisos para crear o editar productos."))


def _save_base64_item_image(item_code, image_base64):
	"""Decode base64 image data URL, resize/pad to 800x800 PNG, and return /files/ URL."""
	import base64
	import io
	import os
	import re
	import time

	if not image_base64 or not isinstance(image_base64, str):
		return None

	if "," in image_base64:
		_header, encoded = image_base64.split(",", 1)
	else:
		encoded = image_base64

	raw_bytes = base64.b64decode(encoded)
	safe_slug = re.sub(r"[^a-zA-Z0-9_-]+", "_", item_code.lower()).strip("_") or "item"
	filename = f"{safe_slug}_{int(time.time())}.png"
	site_files = frappe.get_site_path("public", "files")
	os.makedirs(site_files, exist_ok=True)
	filepath = os.path.join(site_files, filename)

	try:
		from PIL import Image, ImageOps

		img = Image.open(io.BytesIO(raw_bytes))
		img = ImageOps.exif_transpose(img)
		img = img.convert("RGB")
		img = ImageOps.fit(img, (800, 800), method=Image.Resampling.LANCZOS)
		img.save(filepath, "PNG", optimize=True)
	except Exception:
		with open(filepath, "wb") as f:
			f.write(raw_bytes)

	return f"/files/{filename}"


def _generate_clean_item_code(item_name, item_group=""):
	"""Generate a clean human-readable SKU code from item_name and item_group."""
	import re
	import unicodedata

	def _ascii(txt):
		norm = unicodedata.normalize("NFKD", txt or "")
		return "".join(c for c in norm if not unicodedata.combining(c)).upper()

	grp_clean = _ascii(item_group)
	name_clean = _ascii(item_name)
	words = [w for w in re.split(r"[^A-Z0-9.]+", name_clean) if w]

	prefix = "PROD"
	if "SOMIER" in grp_clean or "SOMIER" in name_clean:
		prefix = "SOM"
	elif "ESPALD" in grp_clean or "ESPALD" in name_clean:
		prefix = "ESP"
	elif "CANNON" in grp_clean or "CANNON" in name_clean:
		prefix = "CANNON"
	elif "EDRE" in grp_clean or "EDRE" in name_clean:
		prefix = "EDRE"
	elif "ORTO" in grp_clean or "ORTO" in name_clean:
		prefix = "ORTO"
	elif words:
		prefix = words[0][:6]

	plaza_token = ""
	m_plaza = re.search(r"(\d+(?:\.\d+)?)\s*(?:PLAZA|P\b)", name_clean)
	if m_plaza:
		plaza_token = f"{m_plaza.group(1)}P"

	stop_words = {
		"COLCHON",
		"COLCHONES",
		"SOMIER",
		"SOMIERES",
		"ESPALDAR",
		"ESPALDARES",
		"CANNON",
		"EDREDONADO",
		"ORTOPEDICO",
		"PLAZA",
		"PLAZAS",
		"CM",
		"DE",
		"EL",
		"LA",
		"CON",
	}
	tail_words = [w for w in words if w not in stop_words and not re.match(r"^\d+(\.\d+)?P?$", w)]
	tail = tail_words[-1][:4] if tail_words else ""

	parts = [p for p in (prefix, plaza_token, tail) if p]
	base_code = "-".join(parts) if len(parts) > 1 else f"{prefix}-01"
	candidate = base_code
	counter = 1
	while frappe.db.exists("Item", candidate):
		counter += 1
		candidate = f"{base_code}-{counter:02d}"
	return candidate


def _ensure_and_get_color_attribute():
	"""Ensure the 'Color' Item Attribute exists and return its ordered options + standard colors."""
	default_colors = [
		("Negro", "NEG"),
		("Plomo", "PLO"),
		("Café", "CAF"),
		("Azul Marino", "AZM"),
		("Arena", "ARE"),
		("Crema", "CRE"),
		("Fucsia", "FUC"),
		("Palo Rosa", "PRO"),
		("Lila", "LIL"),
		("Calipso", "CAL"),
		("Verde Petróleo", "VPE"),
	]

	if not frappe.db.exists("Item Attribute", "Color"):
		attr_doc = frappe.new_doc("Item Attribute")
		attr_doc.attribute_name = "Color"
		attr_doc.numeric_values = 0
		for val, abbr in default_colors:
			attr_doc.append("item_attribute_values", {"attribute_value": val, "abbr": abbr})
		attr_doc.flags.ignore_permissions = True
		attr_doc.insert(ignore_permissions=True)
	else:
		attr_doc = frappe.get_doc("Item Attribute", "Color")

	color_options = [
		{"value": r.attribute_value, "abbr": r.abbr}
		for r in (attr_doc.item_attribute_values or [])
		if r.attribute_value
	]

	# Identify colors actively used by existing furniture variants so 1-click "Colores estándar" matches catalog
	used_color_set = set()
	active_variants = frappe.get_all(
		"Item",
		filters={"variant_of": ["is", "set"], "disabled": 0},
		pluck="name",
		limit=2000,
	)
	if active_variants:
		used_rows = frappe.get_all(
			"Item Variant Attribute",
			filters={"parent": ["in", active_variants], "attribute": "Color"},
			pluck="attribute_value",
		)
		used_color_set = {c for c in used_rows if c}

	standard_colors = [c["value"] for c in color_options if c["value"] in used_color_set]
	if not standard_colors:
		default_names = {val for val, _ in default_colors}
		standard_colors = [c["value"] for c in color_options if c["value"] in default_names] or [
			c["value"] for c in color_options
		]

	return attr_doc, color_options, standard_colors


def _item_has_ledger_or_submitted_docs(item_code):
	"""Return True if ERPNext would forbid toggling has_variants in-place on this Item."""
	if not item_code:
		return False
	if frappe.db.exists("Stock Ledger Entry", {"item_code": item_code}):
		return True
	for child_dt in (
		"Sales Invoice Item",
		"POS Invoice Item",
		"Delivery Note Item",
		"Purchase Receipt Item",
		"Purchase Invoice Item",
		"Stock Entry Detail",
		"Stock Reconciliation Item",
	):
		if frappe.db.exists(child_dt, {"item_code": item_code, "docstatus": 1}):
			return True
	return False


@frappe.whitelist()
def create_pos_color_attribute(pos_profile, color_name):
	"""Add a new color value to the 'Color' Item Attribute directly from POS."""
	import re
	import unicodedata

	pos_profile = _normalize_pos_profile_name(pos_profile)
	_verify_pos_item_permission(pos_profile)

	clean_color = re.sub(r"\s+", " ", (color_name or "").strip())
	if not clean_color:
		frappe.throw(_("Por favor escriba el nombre del nuevo color."))
	if len(clean_color) > 40 or any(ch in clean_color for ch in ("<", ">", '"', "'", ";")):
		frappe.throw(_("El nombre del color contiene caracteres no permitidos o es demasiado largo."))

	# Normalize lowercase entries cleanly ("azul turquesa" -> "Azul Turquesa")
	if clean_color == clean_color.lower():
		clean_color = " ".join(w.capitalize() for w in clean_color.split(" "))

	attr_doc, _opts, _std = _ensure_and_get_color_attribute()

	for row in attr_doc.item_attribute_values or []:
		if (row.attribute_value or "").strip().lower() == clean_color.lower():
			return {
				"success": True,
				"already_existed": True,
				"color": {"value": row.attribute_value, "abbr": row.abbr},
				"message": _("El color '{0}' ya existe y fue seleccionado.").format(row.attribute_value),
			}

	norm_ascii = "".join(
		c for c in unicodedata.normalize("NFKD", clean_color) if not unicodedata.combining(c)
	).upper()
	alpha_words = [w for w in re.split(r"[^A-Z0-9]+", norm_ascii) if w]
	if not alpha_words:
		frappe.throw(_("Por favor ingrese un nombre de color válido."))

	if len(alpha_words) >= 2:
		base_abbr = (alpha_words[0][0] + alpha_words[1][:2])[:4]
	else:
		base_abbr = alpha_words[0][:3]
	if len(base_abbr) < 2:
		base_abbr = (base_abbr + "XX")[:3]

	existing_abbrs = {(r.abbr or "").strip().upper() for r in (attr_doc.item_attribute_values or [])}
	candidate_abbr = base_abbr
	seq = 2
	while candidate_abbr in existing_abbrs:
		candidate_abbr = f"{base_abbr[:3]}{seq}"
		seq += 1

	attr_doc.append(
		"item_attribute_values",
		{
			"attribute_value": clean_color,
			"abbr": candidate_abbr,
		},
	)
	attr_doc.flags.ignore_permissions = True
	attr_doc.save(ignore_permissions=True)
	frappe.clear_document_cache("Item Attribute", "Color")

	return {
		"success": True,
		"already_existed": False,
		"color": {"value": clean_color, "abbr": candidate_abbr},
		"message": _("Color '{0}' agregado y seleccionado.").format(clean_color),
	}


@frappe.whitelist()
def get_pos_item_form_data(pos_profile, item_code=None):
	"""Return metadata (groups, warehouse mappings, UOMs) and current item fields for POS Create/Edit modal."""
	pos_profile = _normalize_pos_profile_name(pos_profile)
	_verify_pos_item_permission(pos_profile)

	pos_profile_doc = frappe.get_cached_doc("POS Profile", pos_profile)
	company = pos_profile_doc.company
	price_list = pos_profile_doc.selling_price_list or "Standard Selling"

	groups = frappe.get_all(
		"Item Group",
		filters={"is_group": 0},
		fields=["name", "parent_item_group"],
		order_by="name asc",
	)
	boilerplate_groups = {
		"all item groups",
		"todos los grupos de artículos",
		"materia prima",
		"raw material",
		"servicios",
		"services",
		"sub-ensambles",
		"sub-ensamblajes",
		"sub assemblies",
		"consumibles",
		"consumible",
		"consumable",
		"productos",
		"products",
	}
	clean_groups = [g for g in groups if g.name.strip().lower() not in boilerplate_groups]
	allowed_profile_groups = set(_get_pos_profile_allowed_item_groups(pos_profile_doc) or [])
	if allowed_profile_groups:
		filtered_groups = [g for g in clean_groups if g.name in allowed_profile_groups]
		if filtered_groups:
			clean_groups = filtered_groups

	# Resolve default warehouse per Item Group
	group_names = [g.name for g in clean_groups]
	ig_defaults = {}
	if group_names:
		rows = frappe.get_all(
			"Item Default",
			filters={"parent": ["in", group_names], "parenttype": "Item Group", "company": company},
			fields=["parent", "default_warehouse"],
		)
		for r in rows:
			if r.default_warehouse:
				wh_label = frappe.db.get_value("Warehouse", r.default_warehouse, "warehouse_name") or r.default_warehouse
				ig_defaults[r.parent] = {
					"warehouse": r.default_warehouse,
					"warehouse_name": wh_label,
				}

	default_wh_label = (
		frappe.db.get_value("Warehouse", pos_profile_doc.warehouse, "warehouse_name") or pos_profile_doc.warehouse
	)
	for g in clean_groups:
		if g.name not in ig_defaults:
			ig_defaults[g.name] = {
				"warehouse": pos_profile_doc.warehouse,
				"warehouse_name": default_wh_label,
			}

	has_dimensions = bool(frappe.db.has_column("Item", "custom_ancho_cm"))
	has_plazas = bool(frappe.db.has_column("Item", "custom_plazas"))

	from pos_next.api.utilities import user_can_view_cost_price

	can_view_cost = user_can_view_cost_price(pos_profile)
	_attr_doc, color_options, standard_colors = _ensure_and_get_color_attribute()

	item_payload = None
	if item_code and frappe.db.exists("Item", item_code):
		doc = frappe.get_doc("Item", item_code)
		price_lookup_code = item_code
		if cint(doc.has_variants):
			first_var = frappe.db.get_value("Item", {"variant_of": doc.name, "disabled": 0}, "name")
			if first_var:
				price_lookup_code = first_var
		selling_rate = flt(
			frappe.db.get_value(
				"Item Price",
				{"item_code": price_lookup_code, "price_list": price_list, "selling": 1},
				"price_list_rate",
			)
			or getattr(doc, "custom_precio_venta", 0)
			or doc.standard_rate
			or 0
		)
		cost_rate = (
			flt(
				getattr(doc, "custom_costo_fabricacion", 0)
				or frappe.db.get_value(
					"Item Price",
					{"item_code": price_lookup_code, "price_list": "Precio Fábrica (Costo)"},
					"price_list_rate",
				)
				or doc.valuation_rate
				or 0
			)
			if can_view_cost
			else 0.0
		)
		item_wh_map, wh_name_map, stock_map, _other_map, _reserved_map = _resolve_item_warehouses_and_stock(
			[item_code],
			company=company,
			default_warehouse=pos_profile_doc.warehouse,
		)
		eff_wh = item_wh_map.get(item_code) or pos_profile_doc.warehouse
		doc_ancho = flt(getattr(doc, "custom_ancho_cm", 0))
		doc_largo = flt(getattr(doc, "custom_largo_cm", 0))
		doc_alto = flt(getattr(doc, "custom_alto_cm", 0))
		doc_medida = getattr(doc, "custom_medida", "") or (
			f"{int(doc_ancho)}x{int(doc_largo)}" + (f"x{int(doc_alto)}cm" if doc_alto > 0 else "cm")
			if doc_ancho > 0 and doc_largo > 0
			else ""
		)

		existing_colors = []
		has_ledger_history = 0
		if cint(doc.has_variants):
			v_names = frappe.get_all(
				"Item",
				filters={"variant_of": doc.name, "disabled": 0},
				pluck="name",
			)
			if v_names:
				v_attrs = frappe.get_all(
					"Item Variant Attribute",
					filters={"parent": ["in", v_names], "attribute": "Color"},
					pluck="attribute_value",
				)
				attr_set = {v for v in v_attrs if v}
				existing_colors = [c["value"] for c in color_options if c["value"] in attr_set]
				for extra_c in attr_set:
					if extra_c not in existing_colors:
						existing_colors.append(extra_c)
		elif not doc.variant_of:
			has_ledger_history = 1 if _item_has_ledger_or_submitted_docs(doc.name) else 0

		item_payload = {
			"item_code": doc.name,
			"item_name": doc.item_name,
			"item_group": doc.item_group,
			"stock_uom": doc.stock_uom or "Unidad(es)",
			"image": doc.image or "",
			"disabled": cint(doc.disabled),
			"has_variants": cint(doc.has_variants),
			"variant_of": doc.variant_of or "",
			"existing_colors": existing_colors,
			"has_ledger_history": has_ledger_history,
			"selling_rate": selling_rate,
			"cost_rate": cost_rate,
			"custom_plazas": getattr(doc, "custom_plazas", "") or "",
			"custom_linea_modelo": getattr(doc, "custom_linea_modelo", "") or "",
			"custom_ancho_cm": doc_ancho,
			"custom_largo_cm": doc_largo,
			"custom_alto_cm": doc_alto,
			"custom_medida": doc_medida,
			"warehouse": eff_wh,
			"warehouse_name": wh_name_map.get(eff_wh, eff_wh),
			"actual_qty": flt(stock_map.get(item_code, 0)),
			"safety_stock": flt(getattr(doc, "safety_stock", 0)),
		}

	low_stock_threshold = 10
	if frappe.db.has_column("POS Settings", "low_stock_threshold") and frappe.db.exists("POS Settings", pos_profile):
		low_stock_threshold = cint(frappe.db.get_value("POS Settings", pos_profile, "low_stock_threshold")) or 10

	return {
		"item_groups": [g.name for g in clean_groups],
		"group_warehouses": ig_defaults,
		"default_uom": "Unidad(es)" if frappe.db.exists("UOM", "Unidad(es)") else "Nos",
		"has_dimensions": has_dimensions,
		"has_plazas": has_plazas,
		"plazas_options": ["1 Plaza", "1.5 Plazas", "2 Plazas", "2.5 Plazas / Queen", "3 Plazas / King"],
		"color_options": color_options,
		"standard_colors": standard_colors,
		"default_low_stock_threshold": low_stock_threshold,
		"can_view_cost_price": cint(can_view_cost),
		"item": item_payload,
	}


@frappe.whitelist()
def create_pos_item_group(pos_profile, item_group_name):
	"""Create a new Item Group directly from POS and return its resolved warehouse info."""
	pos_profile = _normalize_pos_profile_name(pos_profile)
	_verify_pos_item_permission(pos_profile)

	clean_group = (item_group_name or "").strip()
	if not clean_group:
		frappe.throw(_("Por favor escriba el nombre de la nueva categoría."))

	pos_profile_doc = frappe.get_cached_doc("POS Profile", pos_profile)
	company = pos_profile_doc.company

	target_wh = pos_profile_doc.warehouse
	if "somier" in clean_group.lower():
		somier_wh = frappe.db.get_value(
			"Warehouse",
			{"company": company, "warehouse_name": ["like", "%Somier%"], "is_group": 0},
			"name",
		)
		if somier_wh:
			target_wh = somier_wh

	if not frappe.db.exists("Item Group", clean_group):
		parent_grp = (
			"Productos"
			if frappe.db.exists("Item Group", "Productos")
			else (
				frappe.db.get_value("Item Group", {"is_group": 1, "parent_item_group": ""}, "name")
				or "Todos los grupos de artículos"
			)
		)
		ig = frappe.new_doc("Item Group")
		ig.item_group_name = clean_group
		ig.parent_item_group = parent_grp
		ig.is_group = 0
		ig.append(
			"item_group_defaults",
			{
				"company": company,
				"default_warehouse": target_wh,
			},
		)
		ig.insert(ignore_permissions=True)
		clean_group = ig.name

	wh_label = frappe.db.get_value("Warehouse", target_wh, "warehouse_name") or target_wh
	frappe.cache().delete_value(f"pos_item_groups:{pos_profile}")

	return {
		"success": True,
		"item_group": clean_group,
		"warehouse": target_wh,
		"warehouse_name": wh_label,
		"message": _("Categoría '{0}' guardada y seleccionada.").format(clean_group),
	}


@frappe.whitelist()
def save_pos_item(pos_profile, item_data):
	"""
	Create or update an Item directly from POS in a single atomic operation:
	- Creates new Item Group if requested
	- Saves/updates Item & custom fields (dimensions, cost, margin, image)
	- Assigns Item Default (warehouse & accounts) based on Item Group
	- Updates Item Price in selling & buying price lists
	- Optionally creates initial Stock Entry (Material Receipt) when creating a new item
	"""
	pos_profile = _normalize_pos_profile_name(pos_profile)
	_verify_pos_item_permission(pos_profile)

	if isinstance(item_data, str):
		item_data = json.loads(item_data)

	pos_profile_doc = frappe.get_cached_doc("POS Profile", pos_profile)
	company = pos_profile_doc.company
	selling_price_list = pos_profile_doc.selling_price_list or "Standard Selling"

	is_new = bool(item_data.get("is_new"))
	item_name = (item_data.get("item_name") or "").strip()
	if not item_name:
		frappe.throw(_("Por favor ingrese el nombre del producto."))

	new_group_name = (item_data.get("new_item_group") or "").strip()
	item_group = new_group_name or (item_data.get("item_group") or "").strip()
	if not item_group:
		frappe.throw(_("Por favor seleccione o escriba una categoría para el producto."))

	# Create new Item Group on the fly if requested
	if not frappe.db.exists("Item Group", item_group):
		parent_grp = (
			"Productos"
			if frappe.db.exists("Item Group", "Productos")
			else (
				frappe.db.get_value("Item Group", {"is_group": 1, "parent_item_group": ""}, "name")
				or "Todos los grupos de artículos"
			)
		)
		ig = frappe.new_doc("Item Group")
		ig.item_group_name = item_group
		ig.parent_item_group = parent_grp
		ig.is_group = 0
		ig.insert(ignore_permissions=True)

	from pos_next.api.utilities import user_can_view_cost_price

	can_view_cost = user_can_view_cost_price(pos_profile)

	selling_rate = flt(item_data.get("selling_rate"))
	if selling_rate < 0:
		frappe.throw(_("El precio de venta no puede ser negativo."))

	cost_rate = max(0.0, flt(item_data.get("cost_rate"))) if can_view_cost else 0.0
	ancho = max(0.0, flt(item_data.get("custom_ancho_cm")))
	largo = max(0.0, flt(item_data.get("custom_largo_cm")))
	alto = max(0.0, flt(item_data.get("custom_alto_cm")))
	plazas = (item_data.get("custom_plazas") or "").strip()
	linea = (item_data.get("custom_linea_modelo") or "").strip()

	enable_variants = bool(cint(item_data.get("has_variants")))
	raw_colors = item_data.get("selected_colors") or []
	selected_colors = []
	for c in raw_colors:
		c_clean = str(c or "").strip()
		if c_clean and c_clean not in selected_colors:
			selected_colors.append(c_clean)

	if enable_variants:
		_attr_doc, valid_color_opts, _std_colors = _ensure_and_get_color_attribute()
		valid_color_map = {opt["value"].lower(): opt["value"] for opt in valid_color_opts}
		normalized_colors = []
		for c_val in selected_colors:
			canonical = valid_color_map.get(c_val.lower())
			if not canonical:
				frappe.throw(_("El color '{0}' no está registrado en el catálogo de colores.").format(c_val))
			if canonical not in normalized_colors:
				normalized_colors.append(canonical)
		selected_colors = normalized_colors
		if not selected_colors:
			frappe.throw(_("Por favor seleccione al menos un color para generar las variantes del producto."))

	archived_item_code = None
	preserved_image = None
	created_variants_count = 0

	if is_new:
		requested_code = (item_data.get("item_code") or "").strip().upper()
		if requested_code:
			if frappe.db.exists("Item", requested_code):
				frappe.throw(_("Ya existe un producto con el código {0}.").format(requested_code))
			item_code = requested_code
		else:
			item_code = _generate_clean_item_code(item_name, item_group)

		item = frappe.new_doc("Item")
		item.item_code = item_code
		item.stock_uom = (
			item_data.get("stock_uom")
			or ("Unidad(es)" if frappe.db.exists("UOM", "Unidad(es)") else "Nos")
		)
		item.is_stock_item = 1
		item.is_sales_item = 1
	else:
		item_code = (item_data.get("item_code") or "").strip()
		if not item_code or not frappe.db.exists("Item", item_code):
			frappe.throw(_("No se encontró el producto {0} para editar.").format(item_code))
		item = frappe.get_doc("Item", item_code)
		if cint(item.has_variants):
			enable_variants = True
		if not can_view_cost:
			cost_rate = flt(
				getattr(item, "custom_costo_fabricacion", 0)
				or frappe.db.get_value(
					"Item Price",
					{"item_code": item.name, "price_list": "Precio Fábrica (Costo)"},
					"price_list_rate",
				)
				or item.valuation_rate
				or 0
			)

		# Safe conversion: if converting a standalone item that already has Stock Ledger / Invoice history,
		# ERPNext forbids flipping has_variants in-place. Archive the standalone SKU cleanly and create a new Template.
		if enable_variants and not cint(item.has_variants) and not item.variant_of:
			if _item_has_ledger_or_submitted_docs(item.name):
				archived_item_code = item.name
				preserved_image = item.image
				preserved_uom = item.stock_uom or "Unidad(es)"
				prev_ig_flag = getattr(frappe.flags, "ignore_permissions", False)
				frappe.flags.ignore_permissions = True
				try:
					item.disabled = 1
					item.flags.ignore_permissions = True
					item.save(ignore_permissions=True)
					frappe.clear_document_cache("Item", archived_item_code)
				finally:
					frappe.flags.ignore_permissions = prev_ig_flag

				from pos_next.realtime_events import emit_item_event as _emit_archived

				_emit_archived(item, "on_update")

				item_code = _generate_clean_item_code(item_name, item_group)
				item = frappe.new_doc("Item")
				item.item_code = item_code
				item.stock_uom = preserved_uom
				item.is_stock_item = 1
				item.is_sales_item = 1
				if preserved_image:
					item.image = preserved_image
				is_new = True

	if enable_variants and not item.variant_of:
		item.has_variants = 1
		item.variant_based_on = "Item Attribute"
		has_color_row = any(r.attribute == "Color" for r in (item.attributes or []))
		if not has_color_row:
			item.append("attributes", {"attribute": "Color"})

	item.item_name = item_name
	item.item_group = item_group
	item.disabled = 1 if cint(item_data.get("disabled")) else 0
	# ERPNext Item.after_insert auto-creates an Item Price if standard_rate > 0, which fails on templates (has_variants=1)
	item.standard_rate = 0 if (is_new and cint(item.has_variants)) else selling_rate
	if can_view_cost and cost_rate > 0:
		item.valuation_rate = cost_rate
	safety_stock = max(0.0, flt(item_data.get("safety_stock")))
	item.safety_stock = safety_stock

	# Handle optional base64 photo upload
	image_base64 = item_data.get("image_base64")
	if image_base64:
		uploaded_url = _save_base64_item_image(item_code, image_base64)
		if uploaded_url:
			item.image = uploaded_url

	# Custom Furniture / Commercial fields (guarded by column checks)
	if frappe.db.has_column("Item", "custom_ancho_cm"):
		item.custom_ancho_cm = ancho
	if frappe.db.has_column("Item", "custom_largo_cm"):
		item.custom_largo_cm = largo
	if frappe.db.has_column("Item", "custom_alto_cm"):
		item.custom_alto_cm = alto
	if frappe.db.has_column("Item", "custom_plazas"):
		item.custom_plazas = plazas
	if frappe.db.has_column("Item", "custom_linea_modelo"):
		item.custom_linea_modelo = linea or item_group
	if can_view_cost and frappe.db.has_column("Item", "custom_costo_fabricacion"):
		item.custom_costo_fabricacion = cost_rate
	if frappe.db.has_column("Item", "custom_precio_venta"):
		item.custom_precio_venta = selling_rate
	if frappe.db.has_column("Item", "custom_margen_mayoreo"):
		item.custom_margen_mayoreo = max(0.0, selling_rate - cost_rate)
	if frappe.db.has_column("Item", "custom_medida"):
		if ancho > 0 and largo > 0:
			dim_str = f"{int(ancho)}x{int(largo)}" + (f"x{int(alto)}cm" if alto > 0 else "cm")
			item.custom_medida = dim_str
		elif item_data.get("custom_medida") is not None:
			item.custom_medida = (item_data.get("custom_medida") or "").strip()

	prev_ignore = getattr(frappe.flags, "ignore_permissions", False)
	frappe.flags.ignore_permissions = True
	try:
		if is_new:
			item.flags.ignore_permissions = True
			item.insert(ignore_permissions=True)
			if cint(item.has_variants) and selling_rate > 0:
				frappe.db.set_value("Item", item.name, "standard_rate", selling_rate, update_modified=False)
				item.standard_rate = selling_rate
		else:
			item.flags.ignore_permissions = True
			item.flags.dont_update_variants = True
			item.save(ignore_permissions=True)

		# Resolve Item Default from Item Group (or parent group) so warehouse & accounts match automatically
		group_default = frappe.db.get_value(
			"Item Default",
			{"parent": item_group, "parenttype": "Item Group", "company": company},
			["default_warehouse", "income_account", "expense_account", "buying_cost_center", "selling_cost_center"],
			as_dict=True,
		)
		if not group_default:
			parent_ig = frappe.db.get_value("Item Group", item_group, "parent_item_group")
			if parent_ig:
				group_default = frappe.db.get_value(
					"Item Default",
					{"parent": parent_ig, "parenttype": "Item Group", "company": company},
					["default_warehouse", "income_account", "expense_account", "buying_cost_center", "selling_cost_center"],
					as_dict=True,
				)

		target_warehouse = (
			(group_default.get("default_warehouse") if group_default else None)
			or pos_profile_doc.warehouse
		)

		existing_id = frappe.db.get_value(
			"Item Default",
			{"parent": item.name, "parenttype": "Item", "company": company},
			"name",
		)
		id_values = {"default_warehouse": target_warehouse}
		if group_default:
			for k in ("income_account", "expense_account", "buying_cost_center", "selling_cost_center"):
				if group_default.get(k):
					id_values[k] = group_default.get(k)

		if existing_id:
			frappe.db.set_value("Item Default", existing_id, id_values)
		else:
			item_reload = frappe.get_doc("Item", item.name)
			row_dict = {"company": company, **id_values}
			item_reload.append("item_defaults", row_dict)
			item_reload.flags.ignore_permissions = True
			item_reload.flags.dont_update_variants = True
			item_reload.save(ignore_permissions=True)

		# Upsert Item Prices (Selling & Cost)
		def _upsert_price(pl_name, rate_val, is_selling=1):
			if not pl_name or not frappe.db.exists("Price List", pl_name):
				return
			existing_price = frappe.db.get_value(
				"Item Price",
				{"item_code": item.name, "price_list": pl_name},
				"name",
			)
			if existing_price:
				frappe.db.set_value("Item Price", existing_price, "price_list_rate", rate_val)
			else:
				ip = frappe.new_doc("Item Price")
				ip.item_code = item.name
				ip.price_list = pl_name
				ip.price_list_rate = rate_val
				ip.selling = 1 if is_selling else 0
				ip.buying = 0 if is_selling else 1
				ip.currency = pos_profile_doc.currency or "BOB"
				ip.flags.ignore_permissions = True
				ip.insert(ignore_permissions=True)

		if not cint(item.has_variants):
			_upsert_price(selling_price_list, selling_rate, is_selling=1)
			if selling_price_list != "Standard Selling":
				_upsert_price("Standard Selling", selling_rate, is_selling=1)
			_upsert_price("Precio Mayoreo Ruffino", selling_rate, is_selling=1)
			if can_view_cost and cost_rate > 0:
				_upsert_price("Precio Fábrica (Costo)", cost_rate, is_selling=0)
		else:
			# Templates in ERPNext cannot hold direct Item Price rows; prices belong to their variants
			frappe.db.delete("Item Price", {"item_code": item.name})

		# Create any missing Color variants & propagate price/cost/warehouse updates if this item is a template
		if cint(item.has_variants):
			if selected_colors:
				from erpnext.controllers.item_variant import create_variant

				template_reload = frappe.get_doc("Item", item.name)
				existing_v_rows = frappe.get_all(
					"Item",
					filters={"variant_of": item.name},
					fields=["name", "disabled"],
				)
				existing_color_to_code = {}
				if existing_v_rows:
					v_attr_rows = frappe.get_all(
						"Item Variant Attribute",
						filters={"parent": ["in", [r.name for r in existing_v_rows]], "attribute": "Color"},
						fields=["parent", "attribute_value"],
					)
					for va in v_attr_rows:
						if va.attribute_value:
							existing_color_to_code[va.attribute_value] = va.parent

				for color_val in selected_colors:
					if color_val in existing_color_to_code:
						existing_v_code = existing_color_to_code[color_val]
						if cint(frappe.db.get_value("Item", existing_v_code, "disabled")):
							frappe.db.set_value("Item", existing_v_code, "disabled", 0, update_modified=False)
						continue

					variant_doc = create_variant(
						template_reload.name,
						{"Color": color_val},
						use_template_image=True,
					)
					variant_doc.item_name = f"{template_reload.item_name} - {color_val}"
					base_v_code = variant_doc.item_code or f"{template_reload.name}-{color_val[:3].upper()}"
					candidate_v_code = base_v_code
					v_seq = 2
					while frappe.db.exists("Item", candidate_v_code):
						candidate_v_code = f"{base_v_code}-{v_seq}"
						v_seq += 1
					variant_doc.item_code = candidate_v_code
					variant_doc.item_group = item_group
					variant_doc.is_stock_item = 1
					variant_doc.is_sales_item = 1
					variant_doc.disabled = 0
					variant_doc.standard_rate = 0
					if can_view_cost and cost_rate > 0:
						variant_doc.valuation_rate = cost_rate
					variant_doc.safety_stock = safety_stock
					if template_reload.image:
						variant_doc.image = template_reload.image

					# Ensure company Item Default on the new variant
					has_co_def = False
					for d_row in variant_doc.item_defaults or []:
						if d_row.company == company:
							for k_def, v_def in id_values.items():
								setattr(d_row, k_def, v_def)
							has_co_def = True
					if not has_co_def:
						variant_doc.append("item_defaults", {"company": company, **id_values})

					variant_doc.flags.ignore_permissions = True
					variant_doc.insert(ignore_permissions=True)
					created_variants_count += 1

			variant_codes = frappe.get_all("Item", filters={"variant_of": item.name}, pluck="name")
			for v_code in variant_codes:
				v_updates = {
					"item_group": item_group,
					"standard_rate": selling_rate,
					"safety_stock": safety_stock,
				}
				if item.image and not frappe.db.get_value("Item", v_code, "image"):
					v_updates["image"] = item.image
				if can_view_cost and cost_rate > 0:
					v_updates["valuation_rate"] = cost_rate
				if frappe.db.has_column("Item", "custom_ancho_cm"):
					v_updates["custom_ancho_cm"] = ancho
				if frappe.db.has_column("Item", "custom_largo_cm"):
					v_updates["custom_largo_cm"] = largo
				if frappe.db.has_column("Item", "custom_alto_cm"):
					v_updates["custom_alto_cm"] = alto
				if frappe.db.has_column("Item", "custom_plazas"):
					v_updates["custom_plazas"] = plazas
				if frappe.db.has_column("Item", "custom_linea_modelo"):
					v_updates["custom_linea_modelo"] = linea or item_group
				if frappe.db.has_column("Item", "custom_medida") and getattr(item, "custom_medida", None):
					v_updates["custom_medida"] = item.custom_medida
				if frappe.db.has_column("Item", "custom_precio_venta"):
					v_updates["custom_precio_venta"] = selling_rate
				if can_view_cost and frappe.db.has_column("Item", "custom_costo_fabricacion") and cost_rate > 0:
					v_updates["custom_costo_fabricacion"] = cost_rate
				if frappe.db.has_column("Item", "custom_margen_mayoreo"):
					v_eff_cost = cost_rate
					if not can_view_cost:
						v_eff_cost = flt(
							frappe.db.get_value("Item", v_code, "custom_costo_fabricacion")
							or cost_rate
						)
					v_updates["custom_margen_mayoreo"] = max(0.0, selling_rate - v_eff_cost)
				frappe.db.set_value("Item", v_code, v_updates, update_modified=False)

				v_def_id = frappe.db.get_value(
					"Item Default",
					{"parent": v_code, "parenttype": "Item", "company": company},
					"name",
				)
				if v_def_id:
					frappe.db.set_value("Item Default", v_def_id, id_values, update_modified=False)

				for pl_target in {selling_price_list, "Standard Selling", "Precio Mayoreo Ruffino"}:
					if pl_target and frappe.db.exists("Price List", pl_target):
						vp_name = frappe.db.get_value("Item Price", {"item_code": v_code, "price_list": pl_target}, "name")
						if vp_name:
							frappe.db.set_value("Item Price", vp_name, "price_list_rate", selling_rate, update_modified=False)
						else:
							vp = frappe.new_doc("Item Price")
							vp.item_code = v_code
							vp.price_list = pl_target
							vp.price_list_rate = selling_rate
							vp.selling = 1
							vp.buying = 0
							vp.currency = pos_profile_doc.currency or "BOB"
							vp.flags.ignore_permissions = True
							vp.insert(ignore_permissions=True)
				if can_view_cost and cost_rate > 0 and frappe.db.exists("Price List", "Precio Fábrica (Costo)"):
					vp_cost = frappe.db.get_value("Item Price", {"item_code": v_code, "price_list": "Precio Fábrica (Costo)"}, "name")
					if vp_cost:
						frappe.db.set_value("Item Price", vp_cost, "price_list_rate", cost_rate, update_modified=False)
					else:
						vp_c = frappe.new_doc("Item Price")
						vp_c.item_code = v_code
						vp_c.price_list = "Precio Fábrica (Costo)"
						vp_c.price_list_rate = cost_rate
						vp_c.selling = 0
						vp_c.buying = 1
						vp_c.currency = pos_profile_doc.currency or "BOB"
						vp_c.flags.ignore_permissions = True
						vp_c.insert(ignore_permissions=True)
				frappe.clear_document_cache("Item", v_code)

		# Optional initial stock when creating a new standalone item (templates cannot hold direct stock)
		opening_stock = flt(item_data.get("opening_stock"))
		if is_new and not cint(item.has_variants) and opening_stock > 0 and target_warehouse:
			se = frappe.new_doc("Stock Entry")
			se.company = company
			se.purpose = "Material Receipt"
			se.stock_entry_type = _resolve_stock_entry_type("Material Receipt")
			se.remarks = f"[POS Stock Inicial] Creación de producto {item.item_name} ({item.name})"
			se.append(
				"items",
				{
					"item_code": item.name,
					"qty": opening_stock,
					"uom": item.stock_uom,
					"stock_uom": item.stock_uom,
					"conversion_factor": 1,
					"t_warehouse": target_warehouse,
					"basic_rate": cost_rate if cost_rate > 0 else selling_rate,
					"allow_zero_valuation_rate": 1 if (cost_rate <= 0 and selling_rate <= 0) else 0,
				},
			)
			se.flags.ignore_permissions = True
			se.insert(ignore_permissions=True)
			se.flags.ignore_permissions = True
			se.submit()
	finally:
		frappe.flags.ignore_permissions = prev_ignore

	frappe.clear_document_cache("Item", item.name)
	frappe.cache().delete_value(f"pos_item_groups:{pos_profile}")

	from pos_next.realtime_events import emit_item_event

	emit_item_event(item, "after_insert" if is_new else "on_update")

	(
		item_wh_map,
		wh_name_map,
		stock_map,
		other_stock_map,
		_reserved_map,
		variant_meta_map,
	) = _resolve_item_warehouses_and_stock(
		[
			{
				"item_code": item.name,
				"item_group": item.item_group,
				"has_variants": cint(item.has_variants),
			}
		],
		company=company,
		default_warehouse=pos_profile_doc.warehouse,
		return_variant_meta=True,
	)
	eff_wh = item_wh_map.get(item.name) or target_warehouse
	actual_qty = flt(stock_map.get(item.name, 0))
	v_meta = variant_meta_map.get(item.name) or {}

	if archived_item_code:
		success_msg = _(
			"Producto '{0}' convertido a plantilla con {1} colores (el código anterior {2} quedó archivado con su historial)."
		).format(item.item_name, v_meta.get("variants_total", created_variants_count), archived_item_code)
	elif is_new and cint(item.has_variants):
		success_msg = _("Producto '{0}' creado con {1} variantes de color.").format(
			item.item_name, v_meta.get("variants_total", created_variants_count)
		)
	elif not is_new and created_variants_count > 0:
		success_msg = _(
			"Producto '{0}' actualizado ({1} nuevos colores agregados)."
		).format(item.item_name, created_variants_count)
	elif is_new:
		success_msg = _("Producto '{0}' creado exitosamente.").format(item.item_name)
	else:
		success_msg = _("Producto '{0}' actualizado exitosamente.").format(item.item_name)

	return {
		"success": True,
		"is_new": is_new,
		"archived_item_code": archived_item_code,
		"created_variants_count": created_variants_count,
		"message": success_msg,
		"item": {
			"name": item.name,
			"item_code": item.name,
			"item_name": item.item_name,
			"item_group": item.item_group,
			"stock_uom": item.stock_uom,
			"uom": item.stock_uom,
			"price_uom": item.stock_uom,
			"conversion_factor": 1,
			"image": item.image,
			"disabled": cint(item.disabled),
			"is_stock_item": 1,
			"is_sales_item": 1,
			"has_variants": cint(item.has_variants),
			"variants_total": cint(v_meta.get("variants_total", 0)),
			"variants_in_stock": cint(v_meta.get("variants_in_stock", 0)),
			"rate": selling_rate,
			"price_list_rate": selling_rate,
			"price_list_rate_price_uom": selling_rate,
			"standard_rate": selling_rate,
			"actual_qty": actual_qty,
			"stock_qty": actual_qty,
			"other_qty": flt(other_stock_map.get(item.name, 0)),
			"warehouse": eff_wh,
			"warehouse_name": wh_name_map.get(eff_wh, eff_wh),
			"custom_medida": getattr(item, "custom_medida", "")
			or (
				f"{int(ancho)}x{int(largo)}" + (f"x{int(alto)}cm" if alto > 0 else "cm")
				if ancho > 0 and largo > 0
				else ""
			),
			"custom_ancho_cm": ancho,
			"custom_largo_cm": largo,
			"custom_alto_cm": alto,
			"custom_plazas": plazas,
			"safety_stock": safety_stock,
			"item_uoms": [],
			"uom_prices": {item.stock_uom: selling_rate},
		},
	}


@frappe.whitelist()
def get_pos_inventory_report(pos_profile):
	"""Return the complete current inventory report for the POS modal and PDF export."""
	pos_profile = _normalize_pos_profile_name(pos_profile)
	if not pos_profile or not frappe.db.exists("POS Profile", pos_profile):
		frappe.throw(_("Perfil de POS no válido."))

	has_access = frappe.db.exists(
		"POS Profile User", {"parent": pos_profile, "user": frappe.session.user}
	)
	if not has_access and not frappe.has_permission("Item", "read"):
		frappe.throw(_("No tiene permisos para consultar el inventario de este POS."))

	pos_profile_doc = frappe.get_cached_doc("POS Profile", pos_profile)
	company = pos_profile_doc.company
	selling_price_list = pos_profile_doc.selling_price_list or "Standard Selling"

	low_stock_threshold = 10
	if frappe.db.has_column("POS Settings", "low_stock_threshold") and frappe.db.exists("POS Settings", pos_profile):
		low_stock_threshold = cint(frappe.db.get_value("POS Settings", pos_profile, "low_stock_threshold")) or 10

	company_warehouses = frappe.get_all(
		"Warehouse",
		filters={"company": company, "is_group": 0, "disabled": 0},
		fields=["name", "warehouse_name", "warehouse_type"],
		order_by="warehouse_name asc",
	)
	company_warehouses = _filter_operational_warehouses(
		company_warehouses,
		company=company,
		preferred_warehouses=[pos_profile_doc.warehouse] if pos_profile_doc.warehouse else None,
	)
	wh_names_list = [w.name for w in company_warehouses]

	# Resolve allowed item groups if POS Profile filters by item_groups
	allowed_groups = set()
	if pos_profile_doc.item_groups:
		for row in pos_profile_doc.item_groups:
			if not row.item_group:
				continue
			ig_bounds = frappe.db.get_value(
				"Item Group", row.item_group, ["lft", "rgt"], as_dict=True
			)
			if ig_bounds:
				descendants = frappe.get_all(
					"Item Group",
					filters={"lft": [">=", ig_bounds.lft], "rgt": ["<=", ig_bounds.rgt]},
					pluck="name",
				)
				allowed_groups.update(descendants)
			else:
				allowed_groups.add(row.item_group)

	item_filters = {
		"disabled": 0,
		"is_stock_item": 1,
		"has_variants": 0,
	}
	if allowed_groups:
		item_filters["item_group"] = ["in", list(allowed_groups)]

	item_fields = [
		"name as item_code",
		"item_name",
		"item_group",
		"stock_uom",
		"image",
		"standard_rate",
		"valuation_rate",
		"safety_stock",
	]
	for optional_col in (
		"custom_medida",
		"custom_ancho_cm",
		"custom_largo_cm",
		"custom_alto_cm",
		"custom_plazas",
		"custom_costo_fabricacion",
		"custom_precio_venta",
	):
		if frappe.db.has_column("Item", optional_col):
			item_fields.append(optional_col)

	raw_items = frappe.get_all(
		"Item",
		filters=item_filters,
		fields=item_fields,
		order_by="item_group asc, item_name asc",
	)

	item_codes = [it.item_code for it in raw_items]
	item_wh_map, wh_name_map, stock_map, other_stock_map, _reserved_map = _resolve_item_warehouses_and_stock(
		item_codes,
		company=company,
		default_warehouse=pos_profile_doc.warehouse,
	)

	# Batch fetch Bin quantities per warehouse
	by_wh_map = {code: {} for code in item_codes}
	if item_codes and wh_names_list:
		bins = frappe.get_all(
			"Bin",
			filters={"item_code": ["in", item_codes], "warehouse": ["in", wh_names_list]},
			fields=["item_code", "warehouse", "actual_qty"],
		)
		for b in bins:
			by_wh_map.setdefault(b.item_code, {})[b.warehouse] = flt(b.actual_qty)

	from pos_next.api.utilities import user_can_view_cost_price

	can_view_cost = user_can_view_cost_price(pos_profile)

	# Batch fetch Item Prices
	selling_price_map = {}
	cost_price_map = {}
	if item_codes:
		price_lists = {selling_price_list, "Precio Mayoreo Ruffino", "Standard Selling"}
		if can_view_cost:
			price_lists.add("Precio Fábrica (Costo)")
		price_lists = list(price_lists)
		prices = frappe.get_all(
			"Item Price",
			filters={"item_code": ["in", item_codes], "price_list": ["in", price_lists]},
			fields=["item_code", "price_list", "price_list_rate"],
		)
		# Priority for selling price: selling_price_list -> Precio Mayoreo Ruffino -> Standard Selling
		by_item_pl = {}
		for p in prices:
			by_item_pl.setdefault(p.item_code, {})[p.price_list] = flt(p.price_list_rate)
		for code, pl_dict in by_item_pl.items():
			sell_val = (
				pl_dict.get(selling_price_list)
				or pl_dict.get("Precio Mayoreo Ruffino")
				or pl_dict.get("Standard Selling")
				or 0.0
			)
			selling_price_map[code] = sell_val
			if can_view_cost and pl_dict.get("Precio Fábrica (Costo)"):
				cost_price_map[code] = pl_dict.get("Precio Fábrica (Costo)")

	enriched_items = []
	groups_seen = set()
	for it in raw_items:
		code = it.item_code
		eff_wh = item_wh_map.get(code) or pos_profile_doc.warehouse
		eff_wh_name = wh_name_map.get(eff_wh, eff_wh)
		primary_qty = flt(stock_map.get(code, 0))
		other_qty = flt(other_stock_map.get(code, 0))

		ancho = flt(it.get("custom_ancho_cm"))
		largo = flt(it.get("custom_largo_cm"))
		alto = flt(it.get("custom_alto_cm"))
		medida = it.get("custom_medida") or (
			f"{int(ancho)}x{int(largo)}" + (f"x{int(alto)}cm" if alto > 0 else "cm")
			if ancho > 0 and largo > 0
			else ""
		)

		sell_rate = (
			selling_price_map.get(code)
			or flt(it.get("custom_precio_venta"))
			or flt(it.get("standard_rate"))
			or 0.0
		)
		cost_rate = (
			(
				flt(it.get("custom_costo_fabricacion"))
				or cost_price_map.get(code)
				or flt(it.get("valuation_rate"))
				or 0.0
			)
			if can_view_cost
			else 0.0
		)

		wh_qtys = {w: flt(by_wh_map.get(code, {}).get(w, 0)) for w in wh_names_list}
		total_company_qty = sum(wh_qtys.values()) if wh_qtys else (primary_qty + other_qty)

		if it.item_group:
			groups_seen.add(it.item_group)

		enriched_items.append(
			{
				"item_code": code,
				"item_name": it.item_name,
				"item_group": it.item_group or "",
				"stock_uom": it.stock_uom or "Unidad(es)",
				"image": it.image or "",
				"custom_medida": medida,
				"custom_plazas": it.get("custom_plazas") or "",
				"selling_rate": sell_rate,
				"cost_rate": cost_rate,
				"safety_stock": flt(it.get("safety_stock") or 0),
				"warehouse": eff_wh,
				"warehouse_name": eff_wh_name,
				"actual_qty": primary_qty,
				"other_qty": other_qty,
				"total_company_qty": total_company_qty,
				"by_warehouse": wh_qtys,
			}
		)

	return {
		"company": company,
		"pos_profile": pos_profile,
		"default_warehouse": pos_profile_doc.warehouse,
		"default_low_stock_threshold": low_stock_threshold,
		"can_view_cost_price": cint(can_view_cost),
		"warehouses": [
			{"warehouse": w.name, "warehouse_name": w.warehouse_name or w.name}
			for w in company_warehouses
		],
		"item_groups": sorted(groups_seen),
		"items": enriched_items,
	}
