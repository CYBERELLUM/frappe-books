// Copyright (c) 2026, Cyberellum Technologies & Laboratory Inc. and contributors
// For license information, please see license.txt

const LIVE = ["QuickBooks Online", "Xero", "Zoho Books", "FreshBooks"];

frappe.ui.form.on("Books Migration", {
	setup(frm) {
		frappe.realtime.on("books_migration_done", (data) => {
			if (data.name === frm.doc.name) frm.reload_doc();
		});
	},
	onload(frm) {
		if (frm.is_new() && !frm.doc.cutover_date) {
			frm.set_value("cutover_date", frappe.datetime.year_start());
		}
	},
	refresh(frm) {
		frm.disable_save_on_submit = true;
		if (frm.is_new()) return;
		const live = LIVE.includes(frm.doc.source);
		const ready = live ? !!frm.doc.external_company_id : !!frm.doc.import_file;
		const running = frm.doc.status === "Running";

		if (live && !running) {
			frm.add_custom_button(
				frm.doc.external_company_id ? __("Reconnect {0}", [frm.doc.source]) : __("Connect {0}", [frm.doc.source]),
				async () => {
					await frm.save();
					const r = await frm.call("connect");
					if (r.message) window.location.href = r.message;
				},
			);
		}
		if (ready && !running) {
			frm.add_custom_button(__("Preview"), async () => {
				await frm.save();
				await frm.call("preview");
				frappe.show_alert({ message: __("Preview started. Results appear here when it finishes."), indicator: "blue" });
				frm.reload_doc();
			}).addClass(frm.doc.status === "Previewed" ? "btn-default" : "btn-primary");
		}
		if (ready && !running && ["Previewed", "Completed with errors", "Completed"].includes(frm.doc.status)) {
			frm.add_custom_button(__("Import now"), () => {
				frappe.confirm(
					__("Bring the previewed records into Burn Books? Records already imported are skipped."),
					async () => {
						await frm.call("start");
						frm.reload_doc();
					},
				);
			}).addClass("btn-primary");
		}
		frm.set_intro(next_step(frm, live, ready), running ? "blue" : "green");
		render_report(frm);
	},
});

function next_step(frm, live, ready) {
	if (frm.doc.status === "Running") return __("Working… this page updates when it finishes.");
	if (!ready) {
		return live
			? __("Next: press Connect {0} and sign in. Nothing is changed in {0}; Burn Books only reads.", [frm.doc.source])
			: __("Next: attach your export file, then press Preview.");
	}
	if (["Draft", "Connected", "Failed"].includes(frm.doc.status)) return __("Next: press Preview to see what will be brought over.");
	if (frm.doc.status === "Previewed") return __("Next: check the preview below, then press Import now.");
	return __("Done. Review any problems listed below; you can fix the source and import again, already imported records are skipped.");
}

function render_report(frm) {
	if (!frm.doc.last_report) return;
	let report;
	try {
		report = JSON.parse(frm.doc.last_report);
	} catch (e) {
		return;
	}
	const rows = (obj) =>
		Object.entries(obj || {})
			.filter(([, v]) => v)
			.map(([k, v]) => `<tr><td>${frappe.utils.escape_html(k.replace(/_/g, " "))}</td><td style="text-align:right">${v}</td></tr>`)
			.join("");
	const list = (items) => (items || []).map((x) => `<li>${frappe.utils.escape_html(x)}</li>`).join("");
	const html = report.error
		? `<div class="alert alert-danger">${frappe.utils.escape_html(report.error)}</div>`
		: `<div class="row">
			<div class="col-sm-4"><h6>${__("Found in {0}", [report.source])}</h6><table class="table table-sm">${rows(report.found)}</table></div>
			<div class="col-sm-4"><h6>${report.dry_run ? __("Would make") : __("Made")}</h6><table class="table table-sm">${rows(report.made)}</table></div>
			<div class="col-sm-4"><h6>${__("Already imported")}</h6><table class="table table-sm">${rows(report.already_imported)}</table></div>
		</div>
		${(report.errors || []).length ? `<h6 class="text-danger">${__("Problems")}</h6><ul>${list(report.errors)}</ul>` : ""}
		${(report.warnings || []).length ? `<h6>${__("Notes")}</h6><ul>${list(report.warnings)}</ul>` : ""}`;
	frm.get_field("report_section").wrapper.find(".migration-report").remove();
	frm.get_field("report_section").wrapper.append(`<div class="migration-report">${html}</div>`);
}
