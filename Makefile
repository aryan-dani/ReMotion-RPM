.PHONY: run test eval build-frontend docker-up docker-down

run:
	python run.py

test:
	pytest -v

eval:
	python -m evaluation.harness

build-frontend:
	cd frontend && npm install && npm run build

docker-up:
	docker-compose up --build

docker-down:
	docker-compose down
