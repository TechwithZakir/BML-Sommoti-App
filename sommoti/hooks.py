app_name = "sommoti"
app_title = "Sommoti"
app_publisher = "Butterfly Group"
app_description = "Sommoti (সম্মতি): the shared approval service for every Butterfly app"
app_email = "dev@butterfly.example"
app_license = "Proprietary"
required_apps = ["butterfly_core"]

# Protected by butterfly_core: triggers refuse UPDATE and DELETE; hash chain; locked copy; replay (M20).
insert_only_doctypes = ["Sommoti Decision", "Sommoti Event", "Sommoti Outcome", "Sommoti Rule Set"]

after_install = "sommoti.setup.install.after_install"

# The approver app (PWA) is served at /approve on the Sommoti site.
website_route_rules = [{"from_route": "/approve/<path:app_path>", "to_route": "approve"}]

scheduler_events = {
	"cron": {
		"* * * * *": ["sommoti.tasks.deliver"],
		"*/5 * * * *": ["sommoti.tasks.step_timers"],
		"30 8 * * *": ["sommoti.tasks.morning_digest"],  # 08:30; System Settings time zone is Asia/Dhaka
	}
}
