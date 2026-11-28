# Copyright (c) 2024, POS Next and contributors
# For license information, please see license.txt

"""
Real-time event handlers for POS Next.
Emits Socket.IO events when stock-affecting transactions occur.
"""

import frappe
from frappe import _

from pos_next.api.items import get_stock_quantities


def _publish_stock_updates_for_items_and_warehouses(doc, item_codes_by_warehouse, event_type, extra_payload=None):
	"""Query fresh Bin quantities for affected items and broadcast pos_stock_update."""
	if not item_codes_by_warehouse:
		return

	all_codes = set().union(*item_codes_by_warehouse.values())
	if not all_codes:
		return

	company = getattr(doc, "company", None)
	if company:
		pos_warehouses = frappe.get_all(
			"POS Profile",
			filters={"disabled": 0, "company": company, "warehouse": ["is", "set"]},
			pluck="warehouse",
		)
		for pos_wh in pos_warehouses:
			if pos_wh:
				item_codes_by_warehouse.setdefault(pos_wh, set()).update(all_codes)

	stock_updates = []
	warehouses = set()
	chunk_size = 400
	for warehouse, codes in item_codes_by_warehouse.items():
		if not warehouse or not codes:
			continue
		warehouses.add(warehouse)
		codes_list = list(codes)
		for idx in range(0, len(codes_list), chunk_size):
			chunk = codes_list[idx : idx + chunk_size]
			warehouse_updates = get_stock_quantities(chunk, warehouse)
			for update in warehouse_updates:
				actual_qty = frappe.utils.flt(update.get("actual_qty"))
				update["actual_qty"] = actual_qty
				update["stock_qty"] = actual_qty if update.get("stock_qty") is None else update["stock_qty"]
				update["warehouse"] = update.get("warehouse") or warehouse
				if update.get("warehouse"):
					warehouses.add(update["warehouse"])
			stock_updates.extend(warehouse_updates)

	if not stock_updates:
		return

	event_data = {
		"warehouses": list(warehouses),
		"stock_updates": stock_updates,
		"timestamp": frappe.utils.now(),
		"event_type": event_type,
	}
	if extra_payload:
		event_data.update(extra_payload)

	frappe.publish_realtime(
		event="pos_stock_update",
		message=event_data,
		user=None,  # Broadcast to all users
		after_commit=True,  # Only emit after successful DB commit
	)


def emit_stock_update_event(doc, method=None):
	"""
	Emit real-time stock update event when Sales Invoice is submitted or cancelled.

	Applies to both POS and ERPNext Desk Sales Invoices whenever update_stock is enabled,
	allowing connected POS terminals to update their cached item quantities in real-time.
	"""
	if not frappe.utils.cint(getattr(doc, "update_stock", 0)):
		return

	try:
		item_codes_by_warehouse = {}
		for item in doc.get("items") or []:
			item_code = getattr(item, "item_code", None)
			warehouse = getattr(item, "warehouse", None)

			# Skip rows that don't affect stock
			if not item_code or not warehouse:
				continue

			if hasattr(item, "is_stock_item") and item.is_stock_item is not None:
				if not int(item.is_stock_item):
					continue
			elif hasattr(item, "stock_qty") and not frappe.utils.flt(item.stock_qty):
				continue

			item_codes_by_warehouse.setdefault(warehouse, set()).add(item_code)

		_publish_stock_updates_for_items_and_warehouses(
			doc,
			item_codes_by_warehouse,
			event_type="cancel" if method == "on_cancel" else "submit",
			extra_payload={"invoice_name": doc.name},
		)

	except Exception as e:
		# Log error but don't fail the transaction
		frappe.log_error(
			title=_("Real-time Stock Update Event Error"),
			message=f"Failed to emit stock update event for {doc.name}: {e!s}",
		)


def emit_erp_stock_voucher_event(doc, method=None):
	"""Emit pos_stock_update when ERPNext inventory vouchers change warehouse Bin quantities."""
	if getattr(doc.flags, "skip_pos_stock_realtime", False):
		return

	if doc.doctype == "Purchase Invoice" and not frappe.utils.cint(getattr(doc, "update_stock", 0)):
		return

	try:
		item_codes_by_warehouse = {}
		is_stock_entry = doc.doctype == "Stock Entry"
		default_from_wh = getattr(doc, "from_warehouse", None)
		default_to_wh = getattr(doc, "to_warehouse", None)
		default_set_wh = getattr(doc, "set_warehouse", None)

		for item in doc.get("items") or []:
			item_code = getattr(item, "item_code", None)
			if not item_code:
				continue

			if hasattr(item, "is_stock_item") and item.is_stock_item is not None and not int(item.is_stock_item):
				continue

			if is_stock_entry:
				candidate_whs = (
					getattr(item, "s_warehouse", None) or default_from_wh,
					getattr(item, "t_warehouse", None) or default_to_wh,
				)
			else:
				candidate_whs = (
					getattr(item, "warehouse", None) or default_set_wh,
					getattr(item, "from_warehouse", None),
					getattr(item, "target_warehouse", None),
				)

			for wh in candidate_whs:
				if wh:
					item_codes_by_warehouse.setdefault(wh, set()).add(item_code)

		_publish_stock_updates_for_items_and_warehouses(
			doc,
			item_codes_by_warehouse,
			event_type="cancel" if method == "on_cancel" else "submit",
			extra_payload={"voucher_type": doc.doctype, "voucher_no": doc.name},
		)
	except Exception as e:
		frappe.log_error(
			title=_("Real-time ERP Stock Voucher Event Error"),
			message=f"Failed to emit stock voucher event for {doc.doctype} {doc.name}: {e!s}",
		)


def emit_draft_order_event(doc, method=None):
	"""Notify connected POS terminals when a Sales Order or Quotation changes state."""
	try:
		frappe.publish_realtime(
			event="pos_draft_updated",
			message={
				"doctype": doc.doctype,
				"name": doc.name,
				"company": getattr(doc, "company", None),
				"status": getattr(doc, "status", None),
				"docstatus": frappe.utils.cint(getattr(doc, "docstatus", 0)),
				"action": method or "update",
				"timestamp": frappe.utils.now(),
			},
			user=None,
			after_commit=True,
		)
	except Exception as e:
		frappe.log_error(
			title=_("Real-time Draft Order Event Error"),
			message=f"Failed to emit draft order event for {doc.doctype} {doc.name}: {e!s}",
		)


def emit_linked_draft_order_event(doc, method=None):
	"""Notify POS terminals when a Sales Invoice linked to a Sales Order/Quotation submits or cancels."""
	try:
		has_linked_quotation = bool(getattr(doc, "custom_against_quotation", None))
		has_linked_item_ref = any(
			getattr(item, "sales_order", None)
			or getattr(item, "quotation", None)
			or getattr(item, "prevdoc_docname", None)
			for item in (doc.get("items") or [])
		)
		if not has_linked_quotation and not has_linked_item_ref:
			return

		frappe.publish_realtime(
			event="pos_draft_updated",
			message={
				"doctype": "Sales Invoice",
				"name": doc.name,
				"company": getattr(doc, "company", None),
				"action": f"invoice_{method or 'submit'}",
				"timestamp": frappe.utils.now(),
			},
			user=None,
			after_commit=True,
		)
	except Exception as e:
		frappe.log_error(
			title=_("Real-time Linked Order Event Error"),
			message=f"Failed to emit linked order event for {doc.name}: {e!s}",
		)


def emit_invoice_created_event(doc, method=None):
	"""
	Emit real-time event when invoice is created.

	This can be used to notify other terminals about new sales,
	update dashboards, or trigger other real-time UI updates.

	Args:
		doc: Sales Invoice document
		method: Hook method name
	"""
	if not doc.is_pos:
		return

	try:
		event_data = {
			"invoice_name": doc.name,
			"grand_total": doc.grand_total,
			"customer": doc.customer,
			"pos_profile": doc.pos_profile,
			"timestamp": frappe.utils.now(),
		}

		frappe.publish_realtime(event="pos_invoice_created", message=event_data, user=None, after_commit=True)

	except Exception as e:
		frappe.log_error(
			title=_("Real-time Invoice Created Event Error"),
			message=f"Failed to emit invoice created event for {doc.name}: {e!s}",
		)


def emit_pos_profile_updated_event(doc, method=None):
	"""
	Emit real-time event when POS Profile is updated.

	This event notifies all connected POS terminals about configuration changes,
	particularly item group filters, allowing them to clear their cache and reload
	items automatically without manual intervention.

	Args:
		doc: POS Profile document
		method: Hook method name (on_update, validate, etc.)
	"""
	try:
		# Check if item_groups have changed by comparing with the original doc
		if doc.has_value_changed("item_groups"):
			# Extract current item groups
			current_item_groups = [{"item_group": ig.item_group} for ig in doc.get("item_groups", [])]

			# Prepare event data
			event_data = {
				"pos_profile": doc.name,
				"item_groups": current_item_groups,
				"timestamp": frappe.utils.now(),
				"change_type": "item_groups_updated",
			}

			# Emit event to all connected clients
			# Event name: pos_profile_updated
			# Clients can subscribe to this event and invalidate their cache
			frappe.publish_realtime(
				event="pos_profile_updated",
				message=event_data,
				user=None,  # Broadcast to all users
				after_commit=True,  # Only emit after successful DB commit
			)

			frappe.logger().info(f"Emitted pos_profile_updated event for {doc.name} - item groups changed")

	except Exception as e:
		# Log error but don't fail the transaction
		frappe.log_error(
			title=_("Real-time POS Profile Update Event Error"),
			message=f"Failed to emit POS profile update event for {doc.name}: {e!s}",
		)


def emit_customer_event(doc, method=None):
	"""
	Emit real-time customer update event.

	This event notifies all connected POS terminals about customer changes,
	allowing them to update their local cache immediately.

	Args:
		doc: Customer document
		method: Hook method name (after_insert, on_update, on_trash)
	"""
	try:
		action = "update"
		if method == "after_insert":
			action = "create"
		elif method == "on_trash":
			action = "delete"

		event_data = {
			"name": doc.name,
			"customer_name": doc.customer_name,
			"mobile_no": doc.mobile_no or "",
			"email_id": doc.email_id or "",
			"tax_id": getattr(doc, "tax_id", "") or "",
			"custom_razon_social": getattr(doc, "custom_razon_social", "") or "",
			"primary_address": getattr(doc, "primary_address", "") or "",
			"customer_group": getattr(doc, "customer_group", "") or "",
			"territory": getattr(doc, "territory", "") or "",
			"disabled": doc.disabled,
			"action": action,
			"timestamp": frappe.utils.now(),
		}

		frappe.publish_realtime(
			event="pos_customer_changed",
			message=event_data,
			user=None,  # Broadcast to all users
			after_commit=True,  # Only emit after successful DB commit
		)

	except Exception as e:
		frappe.log_error(
			title=_("Real-time Customer Update Event Error"),
			message=f"Failed to emit customer update event for {doc.name}: {e!s}",
		)


def emit_item_event(doc, method=None):
	"""
	Emit real-time item / price update event when an Item or Item Price is created, updated, or deleted.
	Notifies all connected POS terminals so they update their in-memory and IndexedDB item prices immediately.
	"""
	try:
		doctype = getattr(doc, "doctype", None)
		if doctype == "Item Price":
			item_code = getattr(doc, "item_code", None)
		else:
			item_code = getattr(doc, "name", None) or getattr(doc, "item_code", None)

		if not item_code:
			return

		if method == "on_trash" and doctype == "Item":
			frappe.publish_realtime(
				event="pos_item_updated",
				message={
					"item_code": item_code,
					"action": "delete",
					"disabled": 1,
					"timestamp": frappe.utils.now(),
				},
				user=None,
				after_commit=True,
			)
			return

		if not frappe.db.exists("Item", item_code):
			return

		item_doc = frappe.get_doc("Item", item_code)

		# Collect selling prices across all selling price lists for this item
		price_rows = frappe.get_all(
			"Item Price",
			filters={"item_code": item_code, "selling": 1},
			fields=["price_list", "price_list_rate", "uom"],
		)
		prices_by_list = {}
		for r in price_rows:
			if r.price_list and r.price_list not in prices_by_list:
				prices_by_list[r.price_list] = frappe.utils.flt(r.price_list_rate)

		custom_price = frappe.utils.flt(getattr(doc if doctype == "Item" else item_doc, "custom_precio_venta", 0))
		if doctype == "Item" and custom_price > 0:
			prices_by_list["Standard Selling"] = custom_price
			prices_by_list["Precio Mayoreo Ruffino"] = custom_price

		selling_rate = (
			(custom_price if (doctype == "Item" and custom_price > 0) else 0.0)
			or prices_by_list.get("Standard Selling")
			or (next(iter(prices_by_list.values())) if prices_by_list else 0.0)
			or custom_price
			or frappe.utils.flt(item_doc.standard_rate)
			or 0.0
		)

		ancho = frappe.utils.flt(getattr(item_doc, "custom_ancho_cm", 0))
		largo = frappe.utils.flt(getattr(item_doc, "custom_largo_cm", 0))
		alto = frappe.utils.flt(getattr(item_doc, "custom_alto_cm", 0))
		medida = getattr(item_doc, "custom_medida", "") or (
			f"{int(ancho)}x{int(largo)}" + (f"x{int(alto)}cm" if alto > 0 else "cm")
			if ancho > 0 and largo > 0
			else ""
		)

		variants_total = 0
		if int(item_doc.has_variants or 0):
			variants_total = int(frappe.db.count("Item", {"variant_of": item_doc.name, "disabled": 0}) or 0)

		event_data = {
			"action": "delete" if int(item_doc.disabled or 0) else "update",
			"item_code": item_doc.name,
			"name": item_doc.name,
			"item_name": item_doc.item_name,
			"item_group": item_doc.item_group,
			"stock_uom": item_doc.stock_uom or "Unidad(es)",
			"uom": item_doc.stock_uom or "Unidad(es)",
			"price_uom": item_doc.stock_uom or "Unidad(es)",
			"image": item_doc.image or "",
			"disabled": int(item_doc.disabled or 0),
			"has_variants": int(item_doc.has_variants or 0),
			"variants_total": variants_total,
			"variant_of": item_doc.variant_of or "",
			"rate": selling_rate,
			"price_list_rate": selling_rate,
			"price_list_rate_price_uom": selling_rate,
			"standard_rate": selling_rate,
			"prices_by_list": prices_by_list,
			"uom_prices": {item_doc.stock_uom or "Unidad(es)": selling_rate},
			"custom_medida": medida,
			"custom_ancho_cm": ancho,
			"custom_largo_cm": largo,
			"custom_alto_cm": alto,
			"custom_plazas": getattr(item_doc, "custom_plazas", "") or "",
			"safety_stock": frappe.utils.flt(getattr(item_doc, "safety_stock", 0)),
			"timestamp": frappe.utils.now(),
		}

		frappe.publish_realtime(
			event="pos_item_updated",
			message=event_data,
			user=None,
			after_commit=True,
		)
	except Exception as e:
		frappe.log_error(
			title=_("Real-time Item Update Event Error"),
			message=f"Failed to emit item update event: {e!s}",
		)
