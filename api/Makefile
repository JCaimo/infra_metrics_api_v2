.PHONY: help up down seed logs test lint fmt security migrate clean

help:
	@grep -E '^[a-zA-Z_-]+:.*?## .*$$' $(MAKEFILE_LIST) | \
		awk 'BEGIN {FS = ":.*?## "}; {printf "  \033[36m%-12s\033[0m %s\n", $$1, $$2}'

up:  ## Levanta el stack completo
	docker compose up -d --build
	@echo "API en http://localhost:8000/docs"

seed:  ## Carga datos de ejemplo + precomputa ventanas
	docker compose --profile seed up seed --build

down:  ## Baja el stack
	docker compose down

clean:  ## Baja el stack y borra volúmenes
	docker compose down -v

logs:  ## Sigue los logs de la API
	docker compose logs -f api

migrate:  ## Aplica migraciones
	docker compose run --rm migrate

test:  ## Corre los tests con coverage
	pytest -v --cov=app --cov-report=term-missing --cov-report=xml

lint:  ## Linter y type checking
	ruff check app tests scripts
	ruff format --check app tests scripts
	mypy app --ignore-missing-imports

fmt:  ## Formatea el código
	ruff format app tests scripts
	ruff check --fix app tests scripts

security:  ## Análisis de seguridad
	bandit -r app -ll
	pip-audit -r requirements.txt
