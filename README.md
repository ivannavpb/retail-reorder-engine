# 📦 Motor de Punto de Reorden Multi-Tienda (`retail-reorder-engine`)

[![CI](https://img.shields.io/badge/CI-GitHub%20Actions-2088FF?logo=githubactions&logoColor=white)](.github/workflows/ci.yml)
[![Python](https://img.shields.io/badge/Python-3.11%2B-3776AB?logo=python&logoColor=white)](pyproject.toml)
[![Streamlit](https://img.shields.io/badge/UI-Streamlit-FF4B4B?logo=streamlit&logoColor=white)](app.py)
[![License: MIT](https://img.shields.io/badge/License-MIT-green.svg)](pyproject.toml)

Sistema analítico y operativo de **reposición de inventario multi-tienda (Reorder Point / ROP)** construido con **Python, SQL y Streamlit**. Calcula sugerencias de abastecimiento desde un Centro de Distribución (CD) hacia múltiples sucursales, evitando quiebres de stock, sobreinventario y sobreasignación de inventario escaso.

> **Nota de portafolio (*clean-room*):** Este proyecto está escrito 100% desde cero con fines demostrativos utilizando un dataset sintético determinístico para una cadena retail ficticia (**NovaRetail**: 1 Centro de Distribución, 3 rutas de despacho, 6 tiendas y 20 SKUs). Los patrones de arquitectura (cálculo set-based en tablas temporales, compromisos virtuales, jerarquía de factores y traza paso a paso) reflejan prácticas reales de sistemas ERP y de datos en producción.

---

## 🎯 Problema que resuelve

En operaciones retail con múltiples sucursales y un centro de distribución central, los cálculos ingenuos de reposición fallan por cuatro causas habituales:
1. **Demanda subestimada por quiebres históricos:** promediar ventas sobre 60 días calendario incluye días en que la tienda estuvo sin stock (`0` ventas), sesgando a la baja el consumo real.
2. **Sobreasignación en el Centro de Distribución:** si 5 tiendas necesitan un SKU con stock escaso en CD, aprobar sugerencias independientes compromete más unidades de las que existen físicamente.
3. **Sobreinventario por desconocer tránsito:** ignorar la mercancía en tránsito genera pedidos duplicados.
4. **Cajas negras sin auditabilidad:** los equipos operativos no confían en sugerencias matemáticas si no pueden auditar el paso a paso de cada número ni por qué un producto fue excluido.

---

## 🏗️ Arquitectura

```mermaid
flowchart LR
    A["Histórico de Ventas<br/>(60 días + stock diario)"] --> C
    B["Parámetros por Tienda,<br/>Jerarquía de Factores<br/>y Reglas de Exclusión"] --> C
    D["Inventario Tiendas<br/>(Físico + En Tránsito)<br/>y Stock CD"] --> C

    subgraph ENGINE["Motor Set-Based SQL + Python"]
        C["Tabla Temporal SQL<br/>(tmp_reorder_candidates)"] --> E["Tope Capacidad Tienda<br/>+ Reparto Proporcional CD<br/>(Largest Remainder)"]
        E --> F{"¿Líneas accionables > 0?"}
        F -- "Sí (Zero-Waste DB)" --> G["Persiste Pedidos, Líneas,<br/>Traza JSON y Compromisos<br/>Virtuales (reserved)"]
        F -- "No (Safe Rollback)" --> H["ROLLBACK TO SAVEPOINT<br/>Conserva sugerencias previas<br/>+ Embudo Diagnóstico"]
    end

    G --> I["Dashboard Streamlit<br/>(Sugerido → Procesado → Recibido)"]
    G --> J["Traslados Internos<br/>(reserved → linked → done)"]
```

---

## 🧮 Lógica Matemática (8 Pasos Explicables)

Cada línea sugerida almacena su traza completa en JSON (`trace_json`), inspeccionable desde la UI:

1. **Consumo Diario Real:**
   $$\text{Consumo Diario} = \frac{\sum \text{Ventas en días válidos}}{\text{Días con stock real (excluyendo feriados)}}$$
2. **Stock de Seguridad:**
   $$\text{Stock de Seguridad} = \text{Consumo Diario} \times \text{Días de Seguridad (tienda)}$$
3. **Base PR:**
   $$\text{Base PR} = (\text{Consumo Diario} \times \text{Tiempo de Distribución}) + \text{Stock de Seguridad}$$
4. **Punto de Reorden (PR):**
   $$\text{PR} = \text{Base PR} + \text{Mínimo de Exhibición (opcional)}$$
5. **Jerarquía de Factores (con procedencia auditable):**
   `1. SKU-Tienda` > `2. Tienda-Categoría` > `3. Categoría Global` > `4. Factor Tienda` > `5. Base (1.0)`
6. **Inventario Ideal y Techo Comercial:**
   $$\text{Techo Ideal} = (\text{Consumo Diario} \times \text{Días Cobertura Ideal} \times \text{Factor Efectivo}) + \text{Mínimo de Exhibición}$$
7. **Condición de Reorden:**
   Se activa solo si el producto no está excluido y $\text{Stock Efectivo} = (\text{Físico} + \text{En Tránsito}) \le \text{PR}$.
8. **Reparto Anti-Sobreasignación en CD:**
   - Calcula $\text{Disponible Real CD} = \max(0, \text{Físico CD} - \text{Compromisos Activos})$.
   - Si la demanda agregada supera el disponible en CD, aplica reparto proporcional entero (**Método de Mayor Resto / Hamilton**), garantizando que $\sum \text{Asignado} \le \text{Disponible Real CD}$.

---

## ✨ Funcionalidades Clave

- **Eficiencia *Zero-Waste DB*:** el cálculo completo corre en `TEMP TABLE` SQL y solo persiste filas accionables (`allocated_qty > 0`), manteniendo la base de datos limpia.
- **Reversión segura (*No-Op Rollback*):** si una corrida filtrada no produce líneas pedibles, un `SAVEPOINT` SQL revierte cualquier liberación previa y explica el motivo exacto mediante un **embudo diagnóstico** (*Evaluados → Excluidos → Bajo PR → Con stock CD*).
- **Ciclo de vida completo de compromisos virtuales:**
  - `reserved` (pedido sugerido bloquea stock en CD para otras tiendas)
  - `linked` (traslado generado e inventario en tránsito actualizado en tienda)
  - `done` (recepción confirmada: descuenta CD físico y suma stock físico en tienda)
  - `released` (cancelación o recálculo libera el stock de inmediato)
- **Simulador en vivo en Streamlit:** edición interactiva de parámetros por tienda (`lead_time_days`, `safety_stock_days`, `ideal_coverage_days`, `store_factor`, `max_capacity_units`), inspector paso a paso, reporte auditable de exclusiones y exportación CSV.

---

## 🚀 Inicio Rápido

### 1. Instalar dependencias

```bash
python -m venv .venv
# Windows (PowerShell)
.\.venv\Scripts\Activate.ps1
# Linux / macOS
# source .venv/bin/activate

pip install -r requirements-dev.txt
pip install -e .
```

### 2. Ejecutar el dashboard interactivo (Streamlit)

```bash
streamlit run app.py
```

Al iniciar por primera vez, la app genera automáticamente la base de datos sintética de **NovaRetail** (`data/novaretail.db`) y ejecuta el cálculo inicial.

### 3. Usar el motor desde la terminal (CLI)

```bash
python cli.py seed
python cli.py run
python cli.py status
```

### 4. Ejecutar pruebas automatizadas y linter

```bash
ruff check src tests app.py cli.py
pytest -v
```

---

## 📁 Estructura del Proyecto

```text
retail-reorder-engine/
├── .github/workflows/ci.yml          # Pipeline CI: ruff + pytest
├── app.py                            # Dashboard interactivo Streamlit
├── cli.py                            # CLI para seed, cálculo y estado
├── src/reorder_engine/
│   ├── config.py                     # Configuración global y validaciones
│   ├── database.py                   # Esquema relacional SQL e índices
│   ├── seed.py                       # Generador determinístico NovaRetail
│   ├── engine.py                     # Motor SQL/Python, reparto CD y traza JSON
│   ├── commitments.py                # Ciclo de vida de compromisos y traslados
│   └── analytics.py                  # Consultas analíticas para UI y CLI
└── tests/
    ├── test_demand_and_rop.py        # Demanda sin quiebres, feriados, fórmulas ROP
    ├── test_factor_hierarchy.py      # Precedencia de factores y procedencia
    ├── test_commitments_and_scarcity.py # Anti-sobreasignación, capacidad y traslados
    └── test_exclusions_and_funnel.py # Exclusiones, rollback seguro y test E2E
```

---

## 👩‍💻 Autoría

Desarrollado por **Ivanna Pérez** — [LinkedIn](https://www.linkedin.com/in/ivanna-p%C3%A9rez-4154382ab) · [GitHub](https://github.com/ivannavpb)
