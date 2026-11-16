# Provenance

This directory is a product fork of T3 Code v0.1.7, commit
`322f6544dfad0a3c8a0c8cbecf2c7f7874b14268`, MIT licensed.
The upstream copyright notice is preserved in LICENSE. UPSTREAM.json records
the original paths and content hashes of the retained upstream files, together
with the hash of the complete original inventory. PRODUCT_PATCHES.json records
reviewed product changes; PRODUCT_REUSE.json identifies the reused presentation
components. Unused upstream applications, providers, native modules and build
scaffolding are excluded. The product build includes only the approved Harnais
composition. Production uses the product backend and the common renderer;
neither upstream server nor developer desktop handlers are bundled.

Product divergence: an explicit, closed desktop composition; common business UI;
remote authenticated backend transport; human decisions; product identity and
updates. The original MIT UI primitives are reused directly. Native provider
integration and business state live behind the unique harness MCP on the server.
