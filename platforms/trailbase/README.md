# TrailBase — source inventory

Pinned TrailBase v0.37.5 source in the source lock. The [pinned repository Compose](https://github.com/trailbaseio/trailbase/blob/5dcb802305af8a62e930613d14489ce4f83a463d/docker-compose.yml) uses a mutable latest image; it must not be used as-is for a ranked run. Resolve the release-specific image digest and verify the official configuration, record API schema, tenant authorization and seeding. No automated launch or seeding is implemented.
