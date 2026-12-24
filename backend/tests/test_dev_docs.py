async def test_the_api_docs_are_only_where_developers_work(client_for):
    async with client_for() as client:
        assert (await client.get("/api/docs")).status_code == 200
        assert (await client.get("/api/openapi.json")).status_code == 200
    async with client_for(env="production") as client:
        assert (await client.get("/api/docs")).status_code == 404
        assert (await client.get("/api/openapi.json")).status_code == 404
