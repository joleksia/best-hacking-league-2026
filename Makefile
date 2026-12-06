# ========

# root directory of the makefile
MK_ROOT	= $(dir $(realpath $(firstword $(MAKEFILE_LIST))))

# ========

PORT = 8000

# ========

IMAGE    = $(TARGET):$(TAG)
TARGET	?= lacznik
TAG		?= latest

# ========

.PHONY : all

all : build run logs


.PHONY : re

re : clean all


.PHONY : clean

clean : stop rm
	docker container prune --force
	docker image rm --force $(TARGET)

# ========

.PHONY : build

build :
	docker build --tag $(IMAGE) $(MK_ROOT)


.PHONY : run

run : rm
	docker run \
		--detach \
		--name $(TARGET) \
		--publish $(PORT):$(PORT) \
		--volume "$(MK_ROOT)/data:/app/data" \
		--volume "$(MK_ROOT)/.env:/app/.env:ro" \
		$(IMAGE)
	docker ps


.PHONY : rm

rm :
	@if docker container inspect $(TARGET) >/dev/null 2>&1; then \
		docker container rm --force $(TARGET) >/dev/null; \
	fi


.PHONY : stop

stop :
	-docker container stop $(TARGET)


.PHONY : logs

logs :
	docker logs --follow $(TARGET)


.PHONY : inspect

inspect :
	docker exec --tty --interactive $(TARGET) bash


# ========

.PHONY : acp-install

acp-install :
	python3 -m lacznik install-acp --docker $(TARGET)

# ========
