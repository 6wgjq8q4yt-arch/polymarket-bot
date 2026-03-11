.PHONY: deploy logs stop restart dry-run test build

# Deploy: build image and start container
deploy:
	docker compose up -d --build

# Stream live logs
logs:
	docker compose logs -f --tail=100

# Stop the bot
stop:
	docker compose down

# Restart the bot
restart:
	docker compose restart bot

# Run in dry-run mode (overrides .env DRY_RUN)
dry-run:
	DRY_RUN=true docker compose up --build

# Run unit tests
test:
	python -m pytest tests/ -v --tb=short

# Build image without starting
build:
	docker compose build --pull
