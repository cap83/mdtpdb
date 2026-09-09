from mdtpdb.protocols.flight_client import MdtpFlightClient

client = MdtpFlightClient(
    "grpc://localhost:8815"
)

session_id = client.login()

print("session =", session_id)

df = client.execute("""
    select
        1 as id,
        2 as id2,
        'hello2' as text
    union all 
    select
        1 as id,
        2 as id2,
        'hello2' as text    
""")

print(df)

df = client.execute("""
    select
        1 as id,
        2 as id2,
        'hello2' as text   
""")

print(df)