from pydantic import BaseModel

class SendCodeSchema(BaseModel):
    phone_number: str

class ConfirmCodeSchema(BaseModel):
    phone_number: str
    code: str

class PasswordSchema(BaseModel):
    phone_number: str
    password: str

class SendMessageSchema(BaseModel):
    phone_number: str
    client_number: str
    message: str
    media_url: str | None = None

class ClientInfoSchema(BaseModel):
    phone_number: str
    client_number: str
    contact_name: str