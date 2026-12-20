# Builds upstream's Dockerfile unchanged ("base"), then layers the fork's
# settings on top ("image"). Used by .github/workflows/ashbruh-image.yml.
variable "VERSION" { default = "dev" }
variable "PLATFORMS" { default = "linux/amd64,linux/arm64" }

target "base" {
  context    = "."
  dockerfile = "Dockerfile"
  platforms  = split(",", PLATFORMS)
  args       = { VERSION = VERSION }
}

target "image" {
  context    = "."
  dockerfile = ".github/ashbruh/ext.Dockerfile"
  contexts   = { base = "target:base" }
  platforms  = split(",", PLATFORMS)
}
