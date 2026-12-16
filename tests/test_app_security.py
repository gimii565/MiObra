import base64
import json
import os
import re
import unittest
from datetime import date, time, timedelta
from io import BytesIO
from unittest.mock import patch
from xml.etree import ElementTree

os.environ["DATABASE_URL"] = "sqlite://"
os.environ["SECRET_KEY"] = "test-only-secret"

import app as application
import config as application_config


class ApplicationSecurityTests(unittest.TestCase):
    def setUp(self):
        self.app = application.app
        self.app.config.update(
            TESTING=True,
            ENABLE_CONTRACTOR_REGISTRATION=False,
            BREVO_API_KEY=None,
            MAIL_FROM_EMAIL=None,
            MAIL_FROM_NAME="MiObra",
            MAIL_USERNAME=None,
            MAIL_PASSWORD=None,
            TURNSTILE_SITE_KEY=None,
            TURNSTILE_SECRET_KEY=None,
            VAPID_PUBLIC_KEY=None,
            VAPID_PRIVATE_KEY=None,
            VAPID_CLAIMS_EMAIL=None,
            WTF_CSRF_ENABLED=False
        )
        with self.app.app_context():
            application.db.drop_all()
            application.db.create_all()
            self.owner = application.Usuario(
                usuario="owner",
                password="unused",
            )
            self.other_owner = application.Usuario(
                usuario="other",
                password="unused",
            )
            application.db.session.add_all([self.owner, self.other_owner])
            application.db.session.flush()
            self.obra = application.Obra(
                nombre="Obra propia",
                usuario_id=self.owner.id,
                fecha_inicio=date.today()
            )
            self.other_obra = application.Obra(
                nombre="Otra obra",
                usuario_id=self.other_owner.id,
                fecha_inicio=date.today()
            )
            application.db.session.add_all([self.obra, self.other_obra])
            application.db.session.flush()
            self.trabajador = application.Trabajador(
                nombre="Trabajador",
                jornal_dia=100,
                jornal_noche=50
            )
            application.db.session.add(self.trabajador)
            application.db.session.flush()
            application.db.session.add(application.TrabajadorObra(
                trabajador_id=self.trabajador.id,
                obra_id=self.other_obra.id,
                jornal_dia=100,
                jornal_noche=50,
                rol="ayuco"
            ))
            lunes = date.today() - timedelta(days=date.today().weekday())
            self.semana = application.Semana(
                trabajador_id=self.trabajador.id,
                obra_id=self.other_obra.id,
                fecha_inicio=lunes,
                saldo_anterior=50,
                jornal_dia=100,
                jornal_noche=50,
                porcentaje_bono=10
            )
            application.db.session.add(self.semana)
            application.db.session.commit()
            self.owner_id = self.owner.id
            self.other_owner_id = self.other_owner.id
            self.obra_id = self.obra.id
            self.other_obra_id = self.other_obra.id
            self.trabajador_id = self.trabajador.id
            self.semana_id = self.semana.id
        self.client = self.app.test_client()

    def tearDown(self):
        with self.app.app_context():
            application.db.session.remove()
            application.db.engine.dispose()

    def login_as_contractor(self, user_id):
        with self.client.session_transaction() as session:
            session.clear()
            session["usuario_id"] = user_id

    def test_postgres_urls_use_the_installed_psycopg2_driver(self):
        self.assertEqual(
            application_config.normalize_database_uri(
                "postgres://user:pass@db.example/app"
            ),
            "postgresql+psycopg2://user:pass@db.example/app"
        )
        self.assertEqual(
            application_config.normalize_database_uri(
                "postgresql://user:pass@db.example/app"
            ),
            "postgresql+psycopg2://user:pass@db.example/app"
        )
        self.assertEqual(
            application_config.normalize_database_uri("sqlite://"),
            "sqlite://"
        )

    def test_pwa_manifest_and_install_controls_are_available(self):
        response = self.client.get("/")
        self.assertEqual(response.status_code, 200)
        html = response.get_data(as_text=True)
        self.assertIn('rel="manifest"', html)
        self.assertIn('id="pwa-install-button"', html)
        self.assertIn("beforeinstallprompt", html)

        manifest_response = self.client.get("/static/manifest.json")
        self.assertEqual(manifest_response.status_code, 200)
        manifest = manifest_response.get_json()
        manifest_response.close()
        self.assertEqual(manifest["display"], "standalone")
        self.assertEqual(manifest["scope"], "/")
        self.assertEqual(
            [icon["sizes"] for icon in manifest["icons"]],
            ["192x192", "512x512"]
        )

    def test_public_homepage_has_indexing_metadata_and_sitemap(self):
        response = self.client.get("/")
        self.assertEqual(response.status_code, 200)
        html = response.get_data(as_text=True)
        self.assertIn('name="robots" content="index,follow"', html)
        self.assertIn(
            'rel="canonical" href="https://miobra.onrender.com/"',
            html
        )
        self.assertIn('"@type": "SoftwareApplication"', html)

        robots = self.client.get("/robots.txt")
        self.assertEqual(robots.status_code, 200)
        self.assertIn(
            "Sitemap: https://miobra.onrender.com/sitemap.xml",
            robots.get_data(as_text=True)
        )

        sitemap = self.client.get("/sitemap.xml")
        self.assertEqual(sitemap.status_code, 200)
        root = ElementTree.fromstring(sitemap.data)
        self.assertEqual(
            root.find(
                "{http://www.sitemaps.org/schemas/sitemap/0.9}url/"
                "{http://www.sitemaps.org/schemas/sitemap/0.9}loc"
            ).text,
            "https://miobra.onrender.com/"
        )

        worker_response = self.client.get("/static/sw.js")
        self.assertEqual(worker_response.status_code, 200)
        worker_script = worker_response.get_data(as_text=True)
        worker_response.close()
        self.assertIn("miobra-static-v5", worker_script)
        root_worker = self.client.get("/sw.js")
        self.assertEqual(root_worker.status_code, 200)
        self.assertEqual(
            root_worker.headers["Service-Worker-Allowed"],
            "/"
        )
        self.assertIn(
            "self.addEventListener('push'",
            root_worker.get_data(as_text=True)
        )
        root_worker.close()

    def test_attendance_api_requires_login_and_project_ownership(self):
        day_index = min(date.today().weekday(), 5)
        dia = ["lunes", "martes", "miercoles", "jueves", "viernes", "sabado"][day_index]
        payload = {"semana_id": self.semana_id, "dia": dia, "tipo": "completo"}

        self.assertEqual(self.client.post("/api/asistencia", json=payload).status_code, 401)
        self.login_as_contractor(self.owner_id)
        self.assertEqual(self.client.post("/api/asistencia", json=payload).status_code, 404)

        with self.app.app_context():
            self.assertEqual(application.Asistencia.query.count(), 0)

    def test_attendance_api_returns_a_rounded_numeric_balance(self):
        self.login_as_contractor(self.other_owner_id)
        dia = ["lunes", "martes", "miercoles", "jueves", "viernes", "sabado"][
            min(date.today().weekday(), 5)
        ]
        response = self.client.post("/api/asistencia", json={
            "semana_id": self.semana_id,
            "dia": dia,
            "tipo": "completo"
        })
        self.assertEqual(response.status_code, 200)
        self.assertIsInstance(response.json["saldo"], float)
        self.assertEqual(response.json["saldo"], 165.0)

    def test_bonus_is_added_to_the_balance_after_payments(self):
        with self.app.app_context():
            semana = application.db.session.get(application.Semana, self.semana_id)
            semana.asistencias.append(application.Asistencia(
                dia="lunes", tipo="completo"
            ))
            semana.pagos.append(application.Pago(monto=25))
            self.assertEqual(application.calcular_saldo(semana), 137.5)

    def test_journal_totals_use_exact_cent_values(self):
        asistencias = [
            application.Asistencia(dia=dia, tipo="completo")
            for dia in ("lunes", "martes", "miercoles")
        ]
        total = application.total_jornal_semana(
            asistencias,
            application.Decimal("0.10"),
            application.Decimal("0.00")
        )
        self.assertEqual(total, application.Decimal("0.30"))

    def test_overtime_uses_eighth_of_daily_wage_and_supports_overnight(self):
        asistencia = application.Asistencia(
            dia="lunes",
            tipo="ninguno",
            hora_extra_inicio=time(22, 0),
            hora_extra_fin=time(2, 0)
        )
        self.assertEqual(
            application.minutos_horas_extra(asistencia),
            4 * 60
        )
        self.assertEqual(
            application.pago_horas_extra(asistencia, application.Decimal("130")),
            application.Decimal("65.00")
        )
        self.assertEqual(
            application.total_jornal_semana(
                [asistencia], application.Decimal("130"), application.Decimal("65")
            ),
            application.Decimal("65.00")
        )

    def test_contractor_can_save_validated_overtime_hours(self):
        self.login_as_contractor(self.other_owner_id)
        dia = ["lunes", "martes", "miercoles", "jueves", "viernes", "sabado"][
            min(date.today().weekday(), 5)
        ]
        response = self.client.post("/api/horas-extra", json={
            "semana_id": self.semana_id,
            "dia": dia,
            "hora_inicio": "22:00",
            "hora_fin": "02:00"
        })
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json["extra_minutos"], 240)
        self.assertEqual(response.json["extra_monto"], 50.0)
        self.assertEqual(response.json["saldo"], 110.0)
        with self.app.app_context():
            asistencia = application.Asistencia.query.filter_by(
                semana_id=self.semana_id, dia=dia
            ).one()
            self.assertEqual(asistencia.hora_extra_inicio, time(22, 0))
            self.assertEqual(asistencia.hora_extra_fin, time(2, 0))

    def test_overtime_rejects_missing_end_time_and_shifts_over_16_hours(self):
        self.login_as_contractor(self.other_owner_id)
        dia = ["lunes", "martes", "miercoles", "jueves", "viernes", "sabado"][
            min(date.today().weekday(), 5)
        ]
        missing_end = self.client.post("/api/horas-extra", json={
            "semana_id": self.semana_id,
            "dia": dia,
            "hora_inicio": "22:00",
            "hora_fin": ""
        })
        too_long = self.client.post("/api/horas-extra", json={
            "semana_id": self.semana_id,
            "dia": dia,
            "hora_inicio": "00:00",
            "hora_fin": "17:00"
        })
        same_time = self.client.post("/api/horas-extra", json={
            "semana_id": self.semana_id,
            "dia": dia,
            "hora_inicio": "22:00",
            "hora_fin": "22:00"
        })
        self.assertEqual(missing_end.status_code, 400)
        self.assertEqual(too_long.status_code, 400)
        self.assertEqual(same_time.status_code, 400)

    def test_overtime_only_pays_the_overlap_with_22_to_06(self):
        self.login_as_contractor(self.other_owner_id)
        dia = ["lunes", "martes", "miercoles", "jueves", "viernes", "sabado"][
            min(date.today().weekday(), 5)
        ]
        partial_overlap = self.client.post("/api/horas-extra", json={
            "semana_id": self.semana_id,
            "dia": dia,
            "hora_inicio": "21:00",
            "hora_fin": "23:00"
        })
        daytime_only = self.client.post("/api/horas-extra", json={
            "semana_id": self.semana_id,
            "dia": dia,
            "hora_inicio": "18:00",
            "hora_fin": "22:00"
        })
        self.assertEqual(partial_overlap.status_code, 200)
        self.assertEqual(partial_overlap.json["extra_minutos"], 60)
        self.assertEqual(partial_overlap.json["extra_monto"], 12.5)
        self.assertEqual(daytime_only.status_code, 400)
        self.assertIn("22:00 y las 06:00", daytime_only.json["error"])

    def test_week_report_shows_overtime_hours_and_amount(self):
        dia = ["lunes", "martes", "miercoles", "jueves", "viernes", "sabado"][
            min(date.today().weekday(), 5)
        ]
        with self.app.app_context():
            semana = application.db.session.get(
                application.Semana, self.semana_id
            )
            semana.asistencias.append(application.Asistencia(
                dia=dia,
                tipo="ninguno",
                hora_extra_inicio=time(22, 0),
                hora_extra_fin=time(2, 0)
            ))
            application.db.session.commit()
        self.login_as_contractor(self.other_owner_id)
        response = self.client.get(
            f"/trabajador/{self.trabajador_id}/semana/reporte"
            f"?obra_id={self.other_obra_id}"
        )
        html = response.get_data(as_text=True)
        self.assertEqual(response.status_code, 200)
        self.assertIn("22:00 - 02:00", html)
        self.assertIn("4 h 0 min", html)
        self.assertIn("Bs. 50.00", html)

    def test_worker_week_shows_overtime_without_edit_controls(self):
        dia = ["lunes", "martes", "miercoles", "jueves", "viernes", "sabado"][
            min(date.today().weekday(), 5)
        ]
        with self.app.app_context():
            semana = application.db.session.get(
                application.Semana, self.semana_id
            )
            semana.asistencias.append(application.Asistencia(
                dia=dia,
                tipo="ninguno",
                hora_extra_inicio=time(22, 0),
                hora_extra_fin=time(2, 0)
            ))
            asignacion_id = application.TrabajadorObra.query.filter_by(
                trabajador_id=self.trabajador_id,
                obra_id=self.other_obra_id
            ).one().id
            application.db.session.commit()

        self.login_as_contractor(self.other_owner_id)
        contractor_week = self.client.get(
            f"/trabajador/{self.trabajador_id}/semana"
            f"?obra_id={self.other_obra_id}"
        )
        self.assertEqual(contractor_week.status_code, 200)
        input_id = f'id="extra-inicio-{dia}"'
        contractor_html = contractor_week.get_data(as_text=True)
        self.assertIn(input_id, contractor_html)
        self.assertIn("Hr. extras", contractor_html)
        self.assertIn("Desde", contractor_html)
        self.assertIn("Hasta", contractor_html)

        with self.client.session_transaction() as session:
            session.clear()
            session["trabajador_id"] = self.trabajador_id
            session["trabajador_obra_id"] = asignacion_id
        worker_week = self.client.get(
            f"/mi-semana/{self.trabajador_id}?obra_id={self.other_obra_id}"
        )
        html = worker_week.get_data(as_text=True)
        self.assertEqual(worker_week.status_code, 200)
        self.assertNotIn(input_id, html)
        self.assertIn("22:00 - 02:00", html)

    def test_weekly_pay_rate_is_not_changed_by_later_worker_edits(self):
        with self.app.app_context():
            semana = application.db.session.get(application.Semana, self.semana_id)
            semana.asistencias.append(application.Asistencia(
                dia="lunes", tipo="completo"
            ))
            semana.trabajador.jornal_dia = 900
            self.assertEqual(application.calcular_saldo(semana), 165)

    def test_owner_can_update_bonus_but_not_another_owners_week(self):
        response = self.client.post(
            f"/semana/{self.semana_id}/bonificacion",
            data={"porcentaje": "25"}
        )
        self.assertEqual(response.status_code, 302)
        self.login_as_contractor(self.owner_id)
        self.assertEqual(self.client.post(
            f"/semana/{self.semana_id}/bonificacion",
            data={"porcentaje": "25"}
        ).status_code, 404)
        self.login_as_contractor(self.other_owner_id)
        self.assertEqual(self.client.post(
            f"/semana/{self.semana_id}/bonificacion",
            data={"porcentaje": "25"}
        ).status_code, 302)
        with self.app.app_context():
            semana = application.db.session.get(application.Semana, self.semana_id)
            self.assertEqual(semana.porcentaje_bono, 25)

    def test_contractor_week_page_renders_bonus_controls(self):
        self.login_as_contractor(self.other_owner_id)
        response = self.client.get(
            f"/trabajador/{self.trabajador_id}/semana?obra_id={self.other_obra_id}"
        )
        self.assertEqual(response.status_code, 200)
        self.assertIn("Guardar bonificación", response.get_data(as_text=True))

    def test_worker_search_only_returns_workers_related_to_contractors_projects(self):
        self.login_as_contractor(self.owner_id)
        own_results = self.client.get(
            "/api/buscar-trabajadores?q=Trabajador"
        ).get_json()
        self.assertEqual(own_results, [])

        self.login_as_contractor(self.other_owner_id)
        related_results = self.client.get(
            "/api/buscar-trabajadores?q=Trabajador"
        ).get_json()
        self.assertEqual(len(related_results), 1)
        self.assertEqual(related_results[0]["id"], self.trabajador_id)

    def test_contractor_creates_worker_with_one_time_access_code(self):
        payload = {
            "nombre": "Nuevo",
            "apellido": "Trabajador",
            "rol": "ayuco",
            "jornal_dia": "120",
            "jornal_noche": "99",
        }
        self.assertEqual(self.client.post(
            f"/obra/{self.obra_id}/trabajador/nuevo", data=payload
        ).status_code, 302)
        self.login_as_contractor(self.owner_id)
        self.assertEqual(
            self.client.get(f"/obra/{self.obra_id}/trabajador/nuevo").status_code,
            200
        )
        form_html = self.client.get(
            f"/obra/{self.obra_id}/trabajador/nuevo"
        ).get_data(as_text=True)
        self.assertIn("calculado automáticamente", form_html)
        self.assertNotIn('name="jornal_noche"', form_html)
        response = self.client.post(
            f"/obra/{self.obra_id}/trabajador/nuevo",
            data=payload,
            follow_redirects=True
        )
        self.assertEqual(response.status_code, 200)
        codigo = re.search(
            r'<code id="codigo-acceso"[^>]*>(.*?)</code>',
            response.get_data(as_text=True),
            re.S
        ).group(1).strip()
        self.assertEqual(len(codigo), 16)
        with self.app.app_context():
            trabajador = application.Trabajador.query.filter_by(nombre="Nuevo").one()
            asignacion = application.TrabajadorObra.query.filter_by(
                trabajador_id=trabajador.id,
                obra_id=self.obra_id,
                activo=True
            ).one()
            self.assertEqual(
                asignacion.codigo_acceso_hash,
                application.hash_codigo_acceso(codigo)
            )
            self.assertEqual(trabajador.jornal_noche, application.Decimal("60.00"))
            self.assertEqual(asignacion.jornal_noche, application.Decimal("60.00"))
            worker_columns = {
                column["name"]
                for column in application.db.inspect(
                    application.db.engine
                ).get_columns("trabajadores")
            }
            self.assertTrue({
                "usuario", "password", "email", "codigo_reset",
                "codigo_reset_expira"
            }.isdisjoint(worker_columns))

        with self.client.session_transaction() as session:
            session.clear()
        response = self.client.post("/trabajador/login", data={
            "obra": "  OBRA PROPIA ",
            "codigo": codigo.lower()
        })
        self.assertEqual(response.status_code, 302)
        with self.client.session_transaction() as session:
            self.assertEqual(session["trabajador_id"], trabajador.id)
            asignacion_id = session["trabajador_obra_id"]
        response = self.client.get(
            f"/mi-semana/{trabajador.id}?obra_id={self.other_obra_id}"
        )
        self.assertEqual(response.status_code, 404)
        with self.client.session_transaction() as session:
            self.assertEqual(session["trabajador_obra_id"], asignacion_id)

    def test_access_code_is_single_display_and_can_be_reissued(self):
        self.login_as_contractor(self.owner_id)
        created = self.client.post(
            f"/obra/{self.obra_id}/trabajador/nuevo",
            data={
                "nombre": "Trabajador código",
                "jornal_dia": "100",
                "jornal_noche": "50",
                "rol": "ayuco",
            },
            follow_redirects=True
        )
        old_code = re.search(
            r'<code id="codigo-acceso"[^>]*>(.*?)</code>',
            created.get_data(as_text=True),
            re.S
        ).group(1).strip()
        with self.app.app_context():
            trabajador_id = application.Trabajador.query.filter_by(
                nombre="Trabajador código"
            ).one().id
        with self.client.session_transaction() as session:
            session.pop("codigo_acceso_temporal", None)
        self.assertEqual(self.client.get(
            f"/obra/{self.obra_id}/trabajador/{trabajador_id}/codigo"
        ).status_code, 404)

        renewed = self.client.post(
            f"/obra/{self.obra_id}/trabajador/{trabajador_id}/codigo/nuevo",
            follow_redirects=True
        )
        new_code = re.search(
            r'<code id="codigo-acceso"[^>]*>(.*?)</code>',
            renewed.get_data(as_text=True),
            re.S
        ).group(1).strip()
        self.assertNotEqual(new_code, old_code)

        with self.client.session_transaction() as session:
            session.clear()
        rejected = self.client.post("/trabajador/login", data={
            "obra": "Obra propia",
            "codigo": old_code
        })
        self.assertIn("incorrectos", rejected.get_data(as_text=True))
        accepted = self.client.post("/trabajador/login", data={
            "obra": "Obra propia",
            "codigo": new_code
        })
        self.assertEqual(accepted.status_code, 302)

    def test_contractor_can_view_consolidated_project_report(self):
        self.login_as_contractor(self.other_owner_id)
        with self.app.app_context():
            obra = application.db.session.get(
                application.Obra, self.other_obra_id
            )
            obra.presupuesto_total = 1000
            semana_actual = application.db.session.get(
                application.Semana, self.semana_id
            )
            semana_actual.asistencias.append(application.Asistencia(
                dia="lunes", tipo="completo"
            ))
            semana_actual.pagos.append(application.Pago(monto=25))
            semana_anterior = application.Semana(
                trabajador_id=self.trabajador_id,
                obra_id=self.other_obra_id,
                fecha_inicio=semana_actual.fecha_inicio - timedelta(days=7),
                jornal_dia=100,
                jornal_noche=50,
                porcentaje_bono=0
            )
            semana_anterior.asistencias.append(application.Asistencia(
                dia="lunes", tipo="medio"
            ))
            application.db.session.add_all([
                semana_anterior,
                application.Retiro(
                    obra_id=self.other_obra_id,
                    monto=200,
                    nota="Materiales"
                )
            ])
            application.db.session.commit()
        obra_page = self.client.get(f"/obra/{self.other_obra_id}")
        self.assertIn(
            "Descargar PDF",
            obra_page.get_data(as_text=True)
        )
        obra_html = obra_page.get_data(as_text=True)
        self.assertIn('id="presupuesto"', obra_html)
        self.assertIn('id="semana"', obra_html)
        self.assertIn('id="trabajadores"', obra_html)
        self.assertIn("Presupuesto y movimientos", obra_html)
        self.assertIn("Resumen de la semana", obra_html)
        self.assertIn('data-obra-tab="presupuesto"', obra_html)
        self.assertIn('data-obra-tab="semana"', obra_html)
        self.assertIn('data-obra-tab="trabajadores"', obra_html)
        self.assertIn("mostrarSeccion(nombre)", obra_html)
        response = self.client.get(
            f"/obra/{self.other_obra_id}/reporte"
        )
        self.assertEqual(response.status_code, 200)
        html = response.get_data(as_text=True)
        self.assertIn("Reporte general de obra", html)
        self.assertIn("Retiros de dinero", html)
        self.assertIn("Planillas semanales de todos los trabajadores", html)
        self.assertIn("2 semanas de planilla", html)
        self.assertIn("Bs. 200.00", html)
        self.assertIn("Bs. 150.00", html)
        individual_report = self.client.get(
            f"/trabajador/{self.trabajador_id}/semana/reporte"
            f"?obra_id={self.other_obra_id}"
        )
        self.assertEqual(individual_report.status_code, 200)
        self.assertIn(
            "Reporte Semanal",
            individual_report.get_data(as_text=True)
        )
        self.login_as_contractor(self.owner_id)
        self.assertEqual(
            self.client.get(f"/obra/{self.other_obra_id}/reporte").status_code,
            404
        )

    def test_post_requests_require_a_valid_csrf_token(self):
        self.app.config["WTF_CSRF_ENABLED"] = True
        try:
            login_page = self.client.get("/trabajador/login")
            token = re.search(
                r'name="csrf_token" value="([^"]+)"',
                login_page.get_data(as_text=True)
            ).group(1)
            self.assertEqual(self.client.post(
                "/trabajador/login",
                data={"obra": "Obra propia", "codigo": "INVALIDO"}
            ).status_code, 400)
            valid_token = self.client.post(
                "/trabajador/login",
                data={
                    "csrf_token": token,
                    "obra": "Obra propia",
                    "codigo": "INVALIDO"
                }
            )
            self.assertEqual(valid_token.status_code, 200)
            self.assertIn(
                "incorrectos",
                valid_token.get_data(as_text=True)
            )
            self.assertEqual(self.client.post(
                "/api/asistencia",
                json={}
            ).status_code, 400)
            self.assertEqual(self.client.post(
                "/api/asistencia",
                json={},
                headers={"X-CSRFToken": token}
            ).status_code, 401)
        finally:
            self.app.config["WTF_CSRF_ENABLED"] = False

    def test_state_changes_are_not_triggered_by_get_requests(self):
        self.assertEqual(self.client.get("/logout").status_code, 405)
        self.assertEqual(self.client.get("/trabajador/logout").status_code, 405)
        with self.app.app_context():
            asignacion_id = application.TrabajadorObra.query.filter_by(
                trabajador_id=self.trabajador_id,
                obra_id=self.other_obra_id
            ).one().id
        with self.client.session_transaction() as session:
            session.clear()
            session["trabajador_id"] = self.trabajador_id
            session["trabajador_obra_id"] = asignacion_id
        self.assertEqual(
            self.client.get(
                f"/trabajador/salir-obra/{self.other_obra_id}"
            ).status_code,
            405
        )
        with self.app.app_context():
            asignacion = application.db.session.get(
                application.TrabajadorObra, asignacion_id
            )
            self.assertEqual(asignacion.estado, "activa")

    def test_project_budget_rejects_negative_and_non_finite_values(self):
        self.login_as_contractor(self.owner_id)
        for presupuesto in ("-10", "NaN", "Infinity"):
            with self.subTest(presupuesto=presupuesto):
                response = self.client.post("/obra/nueva", data={
                    "nombre": "Obra inválida",
                    "presupuesto": presupuesto
                })
                self.assertEqual(response.status_code, 400)
        with self.app.app_context():
            self.assertEqual(
                application.Obra.query.filter_by(
                    nombre="Obra inválida"
                ).count(),
                0
            )
        fecha_inicio = (date.today() - timedelta(days=10)).isoformat()
        self.assertEqual(self.client.post("/obra/nueva", data={
            "nombre": "Obra válida",
            "descripcion": "Zona norte",
            "presupuesto": "125.50",
            "fecha_inicio": fecha_inicio
        }).status_code, 302)
        with self.app.app_context():
            obra = application.Obra.query.filter_by(
                nombre="Obra válida"
            ).one()
            self.assertEqual(
                obra.presupuesto_total,
                application.Decimal("125.50")
            )
            self.assertEqual(obra.descripcion, "Zona norte")
            self.assertEqual(obra.fecha_inicio.isoformat(), fecha_inicio)

    def test_project_form_disables_name_autofill_and_shows_date(self):
        self.login_as_contractor(self.owner_id)

        response = self.client.get("/obra/nueva")
        html = response.get_data(as_text=True)

        self.assertIn('name="nombre"', html)
        self.assertIn('autocomplete="off"', html)
        self.assertIn('name="fecha_inicio"', html)
        self.assertIn(
            f'value="{date.today().isoformat()}"',
            html
        )

    def test_project_start_date_rejects_invalid_and_future_dates(self):
        self.login_as_contractor(self.owner_id)
        tomorrow = (date.today() + timedelta(days=1)).isoformat()

        for fecha_inicio in ("fecha-invalida", tomorrow):
            with self.subTest(fecha_inicio=fecha_inicio):
                response = self.client.post("/obra/nueva", data={
                    "nombre": "Obra con fecha inválida",
                    "fecha_inicio": fecha_inicio
                })
                self.assertEqual(response.status_code, 400)

        with self.app.app_context():
            self.assertEqual(
                application.Obra.query.filter_by(
                    nombre="Obra con fecha inválida"
                ).count(),
                0
            )

    def test_project_photos_offer_camera_and_gallery_choices(self):
        self.login_as_contractor(self.owner_id)

        response = self.client.get(
            f"/obra/{self.obra_id}/fotos"
        )
        html = response.get_data(as_text=True)

        self.assertEqual(response.status_code, 200)
        self.assertIn("Tomar foto", html)
        self.assertIn("Elegir de galería", html)
        self.assertIn("setAttribute('capture', 'environment')", html)
        self.assertIn('accept="image/*"', html)

    def test_money_columns_use_fixed_decimal_storage(self):
        monetary_columns = {
            "obras": ("presupuesto_total",),
            "trabajadores": ("jornal_dia", "jornal_noche"),
            "semanas": (
                "saldo_anterior", "jornal_dia", "jornal_noche"
            ),
            "pagos": ("monto",),
            "retiros": ("monto",),
            "solicitudes": ("jornal_dia", "jornal_noche"),
            "trabajador_obras": ("jornal_dia", "jornal_noche")
        }
        with self.app.app_context():
            inspector = application.db.inspect(application.db.engine)
            for table, names in monetary_columns.items():
                types = {
                    column["name"]: column["type"]
                    for column in inspector.get_columns(table)
                }
                for name in names:
                    with self.subTest(table=table, column=name):
                        self.assertIsInstance(types[name], application.Numeric)
                        self.assertNotIsInstance(types[name], application.Float)

    def test_consolidated_report_can_be_downloaded_as_pdf(self):
        self.login_as_contractor(self.other_owner_id)
        response = self.client.get(
            f"/obra/{self.other_obra_id}/reporte/pdf"
        )
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.mimetype, "application/pdf")
        self.assertTrue(response.data.startswith(b"%PDF"))

    def test_existing_database_migration_removes_old_credentials(self):
        with self.app.app_context():
            with application.db.engine.begin() as connection:
                connection.execute(application.text(
                    "DROP INDEX uq_trabajador_obras_codigo_acceso_hash"
                ))
                connection.execute(application.text(
                    "ALTER TABLE trabajador_obras DROP COLUMN codigo_acceso_hash"
                ))
                connection.execute(application.text(
                    "ALTER TABLE asistencias DROP COLUMN hora_extra_inicio"
                ))
                connection.execute(application.text(
                    "ALTER TABLE asistencias DROP COLUMN hora_extra_fin"
                ))
                connection.execute(application.text(
                    "ALTER TABLE trabajadores ADD COLUMN usuario VARCHAR(100)"
                ))
                connection.execute(application.text(
                    "ALTER TABLE trabajadores ADD COLUMN password VARCHAR(200)"
                ))
                connection.execute(application.text(
                    "ALTER TABLE trabajadores ADD COLUMN email VARCHAR(100)"
                ))
                connection.execute(application.text(
                    "ALTER TABLE trabajadores ADD COLUMN codigo_reset VARCHAR(10)"
                ))
                connection.execute(application.text(
                    "ALTER TABLE trabajadores ADD COLUMN codigo_reset_expira DATETIME"
                ))
                connection.execute(application.text(
                    "UPDATE trabajadores SET usuario = 'legacy', password = 'legacy-hash', "
                    "email = 'legacy@example.test', codigo_reset = '123456', "
                    "codigo_reset_expira = CURRENT_TIMESTAMP"
                ))
            application.migrar_columnas_existentes()
            inspector = application.db.inspect(application.db.engine)
            columns = {
                column["name"]
                for column in inspector.get_columns("trabajador_obras")
            }
            indices = {
                index["name"]: index
                for index in inspector.get_indexes("trabajador_obras")
            }
            self.assertIn("codigo_acceso_hash", columns)
            self.assertTrue(
                indices["uq_trabajador_obras_codigo_acceso_hash"]["unique"]
            )
            worker_columns = {
                column["name"]
                for column in inspector.get_columns("trabajadores")
            }
            self.assertTrue({
                "usuario", "password", "email", "codigo_reset",
                "codigo_reset_expira"
            }.isdisjoint(worker_columns))
            assistance_columns = {
                column["name"]
                for column in inspector.get_columns("asistencias")
            }
            self.assertTrue({
                "hora_extra_inicio", "hora_extra_fin"
            }.issubset(assistance_columns))

    def test_public_account_creation_is_closed(self):
        with self.app.app_context():
            contractors_before = application.Usuario.query.count()
            workers_before = application.Trabajador.query.count()
        self.assertEqual(self.client.post("/trabajador/registro").status_code, 302)
        self.assertEqual(self.client.get("/registro").status_code, 403)
        self.assertEqual(self.client.post("/registro", data={
            "usuario": "public-signup",
            "password": "unaclave-larga",
            "confirmar": "unaclave-larga"
        }).status_code, 403)
        with self.app.app_context():
            self.assertEqual(application.Usuario.query.count(), contractors_before)
            self.assertEqual(application.Trabajador.query.count(), workers_before)
        legacy_login = self.client.post("/trabajador/login", data={
            "usuario": "worker",
            "password": "old-password",
        })
        self.assertEqual(legacy_login.status_code, 200)
        self.assertIn(
            "Ingresa el nombre de la obra",
            legacy_login.get_data(as_text=True)
        )
        self.assertEqual(self.client.get("/recuperar-trabajador").status_code, 404)

    def enable_public_registration(self):
        self.app.config.update(
            ENABLE_CONTRACTOR_REGISTRATION=True,
            BREVO_API_KEY="test-brevo-api-key",
            MAIL_FROM_EMAIL="mailer@example.test",
            MAIL_FROM_NAME="MiObra",
            TURNSTILE_SITE_KEY="test-site-key",
            TURNSTILE_SECRET_KEY="test-secret-key"
        )

    def test_registration_username_does_not_autofill_from_email(self):
        self.enable_public_registration()
        response = self.client.get("/registro")

        self.assertIn(
            'name="usuario" placeholder="Ej: juan123"',
            response.get_data(as_text=True)
        )
        self.assertIn(
            'autocomplete="off" autocapitalize="none" spellcheck="false"',
            response.get_data(as_text=True)
        )

    def test_email_delivery_uses_brevo_https_api(self):
        self.enable_public_registration()
        with self.app.app_context(), patch.object(
            application.urllib.request,
            "urlopen",
            return_value=BytesIO(b'{"id":"email-id"}')
        ) as send_request:
            application.enviar_codigo_registro(
                "destinatario@example.test",
                "123456"
            )

        request = send_request.call_args.args[0]
        self.assertEqual(
            request.full_url,
            "https://api.brevo.com/v3/smtp/email"
        )
        self.assertEqual(request.get_method(), "POST")
        self.assertEqual(
            request.get_header("Api-key"),
            "test-brevo-api-key"
        )
        self.assertEqual(
            json.loads(request.data),
            {
                "sender": {
                    "name": "MiObra",
                    "email": "mailer@example.test"
                },
                "to": [{"email": "destinatario@example.test"}],
                "subject": "Verifica tu correo - MiObra",
                "textContent": (
                    "Tu código para crear tu cuenta de contratista en MiObra "
                    "es: 123456\n\nEste código vence en 15 minutos. Si no "
                    "solicitaste esta cuenta, puedes ignorar este mensaje."
                )
            }
        )

    def test_existing_smtp_email_configuration_remains_supported(self):
        self.app.config.update(
            MAIL_USERNAME="mailer@example.test",
            MAIL_PASSWORD="test-mail-password"
        )
        with self.app.app_context(), patch.object(
            application.smtplib,
            "SMTP"
        ) as smtp:
            application.enviar_codigo_email(
                "destinatario@example.test",
                "123456"
            )

        smtp.assert_called_once_with("smtp.gmail.com", 587, timeout=10)
        smtp.return_value.__enter__.return_value.starttls.assert_called_once()
        smtp.return_value.__enter__.return_value.login.assert_called_once_with(
            "mailer@example.test",
            "test-mail-password"
        )
        smtp.return_value.__enter__.return_value.sendmail.assert_called_once()

    def submit_registration(self, **overrides):
        data = {
            "nombre_completo": "Nuevo",
            "apellido": "Contratista",
            "usuario": "nuevo.contratista",
            "email": "nuevo@example.test",
            "telefono": "70000000",
            "password": "una-clave-segura",
            "confirmar": "una-clave-segura",
            "cf-turnstile-response": "valid-turnstile-token"
        }
        data.update(overrides)
        return self.client.post("/registro", data=data)

    def test_public_registration_creates_account_only_after_email_code(self):
        self.enable_public_registration()
        with patch.object(application, "verificar_turnstile", return_value=True), \
             patch.object(application, "enviar_codigo_registro") as send_code:
            response = self.submit_registration()

        self.assertEqual(response.status_code, 302)
        self.assertEqual(response.headers["Location"], "/verificar-registro")
        with self.app.app_context():
            pending = application.RegistroContratistaPendiente.query.one()
            self.assertEqual(pending.email, "nuevo@example.test")
            self.assertNotEqual(pending.password_hash, "una-clave-segura")
            self.assertIsNone(
                application.Usuario.query.filter_by(
                    usuario="nuevo.contratista"
                ).first()
            )
        codigo = send_code.call_args.args[1]

        response = self.client.post(
            "/verificar-registro",
            data={"codigo": codigo}
        )

        self.assertEqual(response.status_code, 302)
        with self.app.app_context():
            user = application.Usuario.query.filter_by(
                usuario="nuevo.contratista"
            ).one()
            self.assertEqual(user.email, "nuevo@example.test")
            self.assertEqual(
                application.RegistroContratistaPendiente.query.count(),
                0
            )
        with self.client.session_transaction() as session:
            self.assertIn("usuario_id", session)

    def test_public_registration_fails_closed_without_provider_settings(self):
        self.app.config.update(ENABLE_CONTRACTOR_REGISTRATION=True)
        response = self.client.get("/registro")
        self.assertEqual(response.status_code, 503)
        self.assertNotIn(
            "Crear cuenta",
            self.client.get("/login").get_data(as_text=True)
        )

    def test_public_registration_requires_brevo_even_with_smtp_settings(self):
        self.app.config.update(
            ENABLE_CONTRACTOR_REGISTRATION=True,
            MAIL_USERNAME="mailer@example.test",
            MAIL_PASSWORD="test-mail-password",
            TURNSTILE_SITE_KEY="test-site-key",
            TURNSTILE_SECRET_KEY="test-secret-key"
        )

        response = self.client.get("/registro")

        self.assertEqual(response.status_code, 503)
        self.assertNotIn(
            'name="usuario"',
            response.get_data(as_text=True)
        )

    def test_registration_link_appears_when_providers_are_configured(self):
        self.enable_public_registration()
        login_page = self.client.get("/login")
        registration_page = self.client.get("/registro")

        self.assertIn("Crear cuenta", login_page.get_data(as_text=True))
        self.assertEqual(registration_page.status_code, 200)
        self.assertIn(
            'data-sitekey="test-site-key"',
            registration_page.get_data(as_text=True)
        )

    def test_public_registration_rejects_invalid_turnstile(self):
        self.enable_public_registration()
        with patch.object(application, "verificar_turnstile", return_value=False), \
             patch.object(application, "enviar_codigo_registro") as send_code:
            response = self.submit_registration()

        self.assertEqual(response.status_code, 400)
        send_code.assert_not_called()
        with self.app.app_context():
            self.assertEqual(
                application.RegistroContratistaPendiente.query.count(),
                0
            )
            self.assertIsNone(
                application.Usuario.query.filter_by(
                    usuario="nuevo.contratista"
                ).first()
            )

    def test_turnstile_requires_expected_action_and_hostname(self):
        self.app.config["TURNSTILE_SECRET_KEY"] = "test-secret-key"
        with self.app.test_request_context(
            "/registro",
            base_url="https://miobra.onrender.com"
        ):
            with patch.object(
                application.urllib.request,
                "urlopen",
                return_value=BytesIO(
                    b'{"success":true,"action":"contractor_signup",'
                    b'"hostname":"miobra.onrender.com"}'
                )
            ):
                self.assertTrue(application.verificar_turnstile("valid-token"))

            with patch.object(
                application.urllib.request,
                "urlopen",
                return_value=BytesIO(
                    b'{"success":true,"action":"contractor_signup",'
                    b'"hostname":"attacker.example"}'
                )
            ):
                self.assertFalse(application.verificar_turnstile("valid-token"))

    def test_registration_code_limited_to_five_attempts(self):
        self.enable_public_registration()
        with patch.object(application, "verificar_turnstile", return_value=True), \
             patch.object(application, "enviar_codigo_registro") as send_code:
            self.assertEqual(self.submit_registration().status_code, 302)
        codigo_correcto = send_code.call_args.args[1]
        codigo_incorrecto = (
            "000000" if codigo_correcto != "000000" else "000001"
        )

        for _ in range(5):
            response = self.client.post(
                "/verificar-registro",
                data={"codigo": codigo_incorrecto}
            )

        self.assertEqual(response.status_code, 429)
        with self.app.app_context():
            self.assertEqual(
                application.RegistroContratistaPendiente.query.count(),
                0
            )
            self.assertIsNone(
                application.Usuario.query.filter_by(
                    usuario="nuevo.contratista"
                ).first()
            )

    def test_registration_resend_has_cooldown(self):
        self.enable_public_registration()
        with patch.object(application, "verificar_turnstile", return_value=True), \
             patch.object(application, "enviar_codigo_registro") as send_code:
            self.assertEqual(self.submit_registration().status_code, 302)
            response = self.client.post(
                "/reenviar-codigo-registro",
                data={"cf-turnstile-response": "valid-turnstile-token"}
            )

        self.assertEqual(response.status_code, 429)
        self.assertEqual(send_code.call_count, 1)

    def test_registration_email_failure_does_not_leave_pending_account(self):
        self.enable_public_registration()
        with patch.object(application, "verificar_turnstile", return_value=True), \
             patch.object(
                 application,
                 "enviar_codigo_registro",
                 side_effect=RuntimeError("SMTP unavailable")
             ), patch.object(application.app.logger, "exception"):
            response = self.submit_registration()

        self.assertEqual(response.status_code, 503)
        with self.app.app_context():
            self.assertEqual(
                application.RegistroContratistaPendiente.query.count(),
                0
            )
            self.assertIsNone(
                application.Usuario.query.filter_by(
                    usuario="nuevo.contratista"
                ).first()
            )

    def test_chat_api_does_not_accept_unauthenticated_messages(self):
        response = self.client.post("/api/enviar_mensaje", json={
            "contenido": "hola",
            "destinatario_tipo": "trabajador",
            "destinatario_id": self.trabajador_id
        })
        self.assertEqual(response.status_code, 401)
        self.assertEqual(
            self.client.get("/api/mensajes/no_leidos").status_code,
            401
        )
        self.assertEqual(self.client.get("/api/push/config").status_code, 401)
        self.assertEqual(
            self.client.post("/api/push/suscripcion", json={}).status_code,
            401
        )
        with self.app.app_context():
            self.assertEqual(application.Mensaje.query.count(), 0)

    def test_push_subscription_is_validated_and_bound_to_logged_in_actor(self):
        self.login_as_contractor(self.other_owner_id)
        self.app.config.update(
            VAPID_PUBLIC_KEY="public-key",
            VAPID_PRIVATE_KEY="private-key",
            VAPID_CLAIMS_EMAIL="mailto:admin@miobra.test"
        )
        payload = {
            "endpoint": "https://fcm.googleapis.com/fcm/send/test-endpoint",
            "keys": {
                "p256dh": base64.urlsafe_b64encode(
                    b"\x04" + b"x" * 64
                ).decode().rstrip("="),
                "auth": base64.urlsafe_b64encode(
                    b"a" * 16
                ).decode().rstrip("=")
            }
        }

        response = self.client.post("/api/push/suscripcion", json=payload)

        self.assertEqual(response.status_code, 200)
        with self.app.app_context():
            saved = application.PushSubscription.query.one()
            self.assertEqual(saved.actor_tipo, "contratista")
            self.assertEqual(saved.actor_id, self.other_owner_id)
        payload["endpoint"] = "https://127.0.0.1/private"
        self.assertEqual(
            self.client.post("/api/push/suscripcion", json=payload).status_code,
            400
        )
        payload["endpoint"] = "https://fcm.googleapis.com/fcm/send/test-endpoint"
        payload["keys"]["p256dh"] = "invalid"
        self.assertEqual(
            self.client.post("/api/push/suscripcion", json=payload).status_code,
            400
        )

    def test_new_chat_message_queues_push_for_recipient_subscription(self):
        self.login_as_contractor(self.other_owner_id)
        self.app.config.update(
            VAPID_PUBLIC_KEY="public-key",
            VAPID_PRIVATE_KEY="private-key",
            VAPID_CLAIMS_EMAIL="mailto:admin@miobra.test"
        )
        with self.app.app_context():
            application.db.session.add(application.PushSubscription(
                endpoint="https://fcm.googleapis.com/fcm/send/worker-device",
                actor_tipo="trabajador",
                actor_id=self.trabajador_id,
                p256dh="p" * 87,
                auth="a" * 22
            ))
            application.db.session.commit()

        with patch.object(application.socketio, "start_background_task") as task:
            response = self.client.post("/api/enviar_mensaje", json={
                "contenido": "Llego mañana",
                "destinatario_tipo": "trabajador",
                "destinatario_id": self.trabajador_id
            })

        self.assertEqual(response.status_code, 200)
        task.assert_called_once()
        payload = task.call_args.args[2]
        self.assertEqual(payload["title"], "Nuevo mensaje de other")
        self.assertEqual(
            payload["url"],
            f"/chat/trabajador/{self.other_owner_id}"
        )

    def test_contractor_dashboard_displays_worker_reminder(self):
        self.login_as_contractor(self.owner_id)

        response = self.client.get("/contratista")

        self.assertEqual(response.status_code, 200)
        self.assertIn(
            "no te olvides de tus trabajadores",
            response.get_data(as_text=True)
        )

    def test_unread_message_notifications_disappear_when_chat_is_read(self):
        self.login_as_contractor(self.other_owner_id)
        with self.app.app_context():
            application.db.session.add_all([
                application.Mensaje(
                    remitente_tipo="trabajador",
                    remitente_id=self.trabajador_id,
                    destinatario_tipo="contratista",
                    destinatario_id=self.other_owner_id,
                    contenido=f"Mensaje {numero}",
                )
                for numero in range(1, 4)
            ])
            application.db.session.commit()

        unread = self.client.get("/api/mensajes/no_leidos")
        self.assertEqual(unread.status_code, 200)
        notification = unread.get_json()[0]
        self.assertEqual(notification["remitente"], "Trabajador")
        self.assertEqual(notification["cantidad"], 3)
        self.assertEqual(
            notification["url"],
            f"/chat/contratista/{self.trabajador_id}"
        )
        chats = self.client.get("/chats").get_data(as_text=True)
        self.assertRegex(
            chats,
            r'id="mensajes-no-leidos-desktop"[^>]*>\s*3\s*</span>'
        )
        self.assertRegex(chats, r'data-unread-chat-badge[^>]*>\s*3\s*</span>')

        self.assertEqual(
            self.client.get(notification["url"]).status_code,
            200
        )
        self.assertEqual(
            self.client.get("/api/mensajes/no_leidos").get_json(),
            []
        )
        chats = self.client.get("/chats").get_data(as_text=True)
        self.assertRegex(
            chats,
            r'id="mensajes-no-leidos-desktop"[^>]*hidden>\s*0\s*</span>'
        )

    def test_chat_message_poll_marks_received_messages_as_read(self):
        self.login_as_contractor(self.other_owner_id)
        with self.app.app_context():
            mensaje = application.Mensaje(
                remitente_tipo="trabajador",
                remitente_id=self.trabajador_id,
                destinatario_tipo="contratista",
                destinatario_id=self.other_owner_id,
                contenido="Mensaje nuevo",
            )
            application.db.session.add(mensaje)
            application.db.session.commit()
            mensaje_id = mensaje.id

        response = self.client.get(
            f"/api/mensajes/contratista/{self.other_owner_id}"
            f"/trabajador/{self.trabajador_id}?desde_id=0"
        )
        self.assertEqual(response.status_code, 200)
        with self.app.app_context():
            mensaje = application.db.session.get(
                application.Mensaje,
                mensaje_id
            )
            self.assertTrue(mensaje.leido)

    def test_chat_requires_a_worker_contractor_relationship(self):
        self.login_as_contractor(self.owner_id)
        response = self.client.post("/api/enviar_mensaje", json={
            "contenido": "no autorizado",
            "destinatario_tipo": "trabajador",
            "destinatario_id": self.trabajador_id
        })
        self.assertEqual(response.status_code, 403)
        self.login_as_contractor(self.other_owner_id)
        self.assertEqual(
            self.client.get(f"/chat/contratista/{self.trabajador_id}").status_code,
            200
        )
        response = self.client.post("/api/enviar_mensaje", json={
            "contenido": "mensaje autorizado",
            "destinatario_tipo": "trabajador",
            "destinatario_id": self.trabajador_id
        })
        self.assertEqual(response.status_code, 200)

    def test_worker_week_page_is_scoped_to_its_own_account(self):
        with self.app.app_context():
            asignacion_id = application.TrabajadorObra.query.filter_by(
                trabajador_id=self.trabajador_id,
                obra_id=self.other_obra_id
            ).one().id
        with self.client.session_transaction() as session:
            session.clear()
            session["trabajador_id"] = self.trabajador_id
            session["trabajador_obra_id"] = asignacion_id
        own_week = self.client.get(
            f"/mi-semana/{self.trabajador_id}?obra_id={self.other_obra_id}"
        )
        self.assertEqual(own_week.status_code, 200)
        self.assertNotIn("Guardar bonificación", own_week.get_data(as_text=True))
        another_worker = self.client.get("/mi-semana/999?obra_id=1")
        self.assertEqual(another_worker.status_code, 404)


if __name__ == "__main__":
    unittest.main()
