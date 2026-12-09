FROM python:3.13-slim
WORKDIR /app
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt
COPY main.py tenant.py task_states.py audit.py approvals.py budget.py cost_report.py biz_metrics.py model_gateway.py model_catalog.py evals.py worker.py outbound.py outbound_email.py outbound_api.py outbound_wordpress.py outbound_facebook.py outbound_brevo.py channels_api.py campaign.py content_plan.py facebook_insights.py facebook_messenger.py outbound_messenger.py channels.py onboard.py business_profile.py data_sources.py secret_box.py sync.py egress.py file_reader.py sheets.py gsc.py kiotviet.py sapo.py pg_source.py provision_sync.py model_input.py agent_output.py research_agent.py ceo_agent.py client_ip.py finance_agent.py auditor_agent.py sales_agent.py marketing_agent.py operations_agent.py strategy_agent.py product_agent.py engineering_agent.py agent_store.py text_guard.py ledger.py ledger_api.py bank_feed.py bank_feed_api.py consents.py consents_api.py support.py support_api.py customer_care_agent.py google_reviews.py weekly_board.py one_leads.py one_leads_api.py one_outreach.py einvoice.py einvoice_api.py ops_report.py scheduler.py schedules_api.py processes.py cases.py cases_api.py dev_dispatch.py dev_runner.py dev_fake_runner.py dev_github.py alembic.ini ./
COPY migrations ./migrations
CMD ["uvicorn", "main:app", "--host", "0.0.0.0", "--port", "8000"]
