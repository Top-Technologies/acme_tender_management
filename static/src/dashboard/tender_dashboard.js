/** @odoo-module **/

import { Component, onWillStart, useState } from "@odoo/owl";
import { registry } from "@web/core/registry";
import { useService } from "@web/core/utils/hooks";

class TenderDashboard extends Component {
    static template = "acme_tender_management.TenderDashboard";
    static props = ["*"];

    setup() {
        this.orm = useService("orm");
        this.action = useService("action");
        this.notification = useService("notification");
        this.state = useState({ counts: {}, stages: [] });
        this.cards = [
            { key: "open", label: "Open Tenders", icon: "fa-folder-open-o" },
            { key: "due", label: "Due in 7 Days", icon: "fa-calendar" },
            { key: "overdue", label: "Overdue Submission", icon: "fa-clock-o" },
            { key: "checklist", label: "Checklist Awaiting Approval", icon: "fa-check-square-o" },
            { key: "security", label: "Open Security Recovery", icon: "fa-bank" },
            { key: "won", label: "Won", icon: "fa-trophy" },
            { key: "lost", label: "Lost / No-Bid", icon: "fa-times-circle-o" },
        ];
        this.reports = [
            { label: "Pipeline Performance", xmlid: "acme_tender_management.action_report_tender_performance_r08" },
            { label: "Bid Security Recovery", xmlid: "acme_tender_management.action_report_open_bid_security_r09" },
            { label: "Win / Loss Analysis", xmlid: "acme_tender_management.action_report_win_loss_r10" },
            { label: "BOQ Completeness Check", xmlid: "acme_tender_management.action_report_boq_completeness" },
            { label: "Library Validity Review", xmlid: "acme_tender_management.action_report_library_expiry" },
        ];
        onWillStart(() => this.refresh());
    }

    async refresh() {
        const data = await this.orm.call("crm.lead", "get_tender_dashboard", []);
        this.state.counts = data.counts;
        this.state.stages = data.stages;
    }

    async openMetric(key, stageId = false) {
        const action = await this.orm.call("crm.lead", "action_tender_dashboard_open", [key, stageId]);
        return this.action.doAction(action);
    }

    openReport(xmlid) {
        return this.action.doAction(xmlid);
    }

    async openTender(id) {
        const action = await this.orm.call("crm.lead", "action_tender_dashboard_record", [id]);
        return this.action.doAction(action);
    }
}

registry.category("actions").add("acme_tender_dashboard", TenderDashboard);
