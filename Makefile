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

all : build run


.PHONY : build

build :
	docker build --tag $(IMAGE) $(MK_ROOT)


.PHONY : run

run : rm
	docker run \
		--detach \
		--name $(TARGET) \
		--publish $(PORT):$(PORT) \
		$(IMAGE)
	docker ps


.PHONY : rm

rm :
	@if docker container inspect $(TARGET) >/dev/null 2>&1; then \
		docker container rm --force $(TARGET) >/dev/null; \
	fi


.PHONY : clean

clean :
	docker container rm --force $(TARGET)
	docker container --force prune
	docker image rm --force $(TARGET)

# ========

