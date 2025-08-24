from fastapi import APIRouter, HTTPException, Depends
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.future import select
from telethon.errors import (
    SessionPasswordNeededError, 
    PhoneCodeInvalidError, 
    PasswordHashInvalidError,
    PhoneNumberInvalidError,
    FloodWaitError,
    RPCError,
    AuthKeyUnregisteredError
)
from telethon.sessions import StringSession
from telethon import TelegramClient
import asyncio
import logging

from shared.schemas.users import (
    SendCodeSchema, 
    ConfirmCodeSchema, 
    PasswordSchema,
    SendMessageSchema, 
    ClientInfoSchema
)
from core.db import get_db
from .models import Users
from modules.telethon.services import create_client

# Logging setup
logging.basicConfig(level=logging.INFO)
logger = logging.getLogger(__name__)

router = APIRouter()


async def get_user_by_phone(db: AsyncSession, phone_number: str) -> Users:
    """Telefon raqam bo'yicha foydalanuvchini olish"""
    result = await db.execute(
        select(Users).where(Users.phone_number == phone_number)
    )
    return result.scalars().first()


async def create_or_get_user(db: AsyncSession, phone_number: str) -> Users:
    """Foydalanuvchini yaratish yoki mavjudini olish"""
    user = await get_user_by_phone(db, phone_number)
    if not user:
        user = Users(phone_number=phone_number)
        db.add(user)
        await db.commit()
        await db.refresh(user)
    return user


async def safe_client_operation(client: TelegramClient, operation_name: str):
    """Client operatsiyalarini xavfsiz bajarish"""
    try:
        if not client.is_connected():
            await client.connect()
        return True
    except AuthKeyUnregisteredError:
        logger.error(f"Auth key unregistered for {operation_name}")
        raise HTTPException(status_code=401, detail="Session yaroqsiz, qaytadan login qiling")
    except FloodWaitError as e:
        logger.error(f"Flood wait error: {e.seconds} seconds")
        raise HTTPException(status_code=429, detail=f"Juda ko'p so'rov. {e.seconds} soniyadan keyin urinib ko'ring")
    except Exception as e:
        logger.error(f"Client connection error in {operation_name}: {str(e)}")
        raise HTTPException(status_code=500, detail=f"Client ulanish xatosi: {str(e)}")


# 1. Send code
@router.post("/send_code")
async def send_code(data: SendCodeSchema, db: AsyncSession = Depends(get_db)):
    """Telefon raqamiga tasdiqlash kodini yuborish"""
    try:
        # Telefon raqamini tozalash va validatsiya
        phone_number = data.phone_number.strip()
        if not phone_number.startswith('+'):
            phone_number = '+' + phone_number
        
        user = await create_or_get_user(db, phone_number)
        
        # Yangi client yaratish (eski sessionni tozalash)
        client = create_client(None)  # Yangi session
        
        await safe_client_operation(client, "send_code")
        
        # Kod so'rash
        logger.info(f"Sending code to {phone_number}")
        sent_code = await client.send_code_request(phone_number)
        
        # Session stringni va phone_code_hash ni saqlash
        user.session_string = StringSession.save(client.session)
        user.phone_code_hash = sent_code.phone_code_hash
        user.is_authenticated = False  # Hali autentifikatsiya qilinmagan
        
        db.add(user)
        await db.commit()
        
        await client.disconnect()
        
        logger.info(f"Code sent successfully to {phone_number}, hash: {sent_code.phone_code_hash[:10]}...")
        return {
            "status": True, 
            "message": "Tasdiqlash kodi yuborildi",
            "phone_number": phone_number
        }
        
    except PhoneNumberInvalidError:
        logger.error(f"Invalid phone number: {data.phone_number}")
        raise HTTPException(status_code=400, detail="Telefon raqam noto'g'ri formatda")
    except FloodWaitError as e:
        logger.error(f"Flood wait error: {e.seconds}")
        raise HTTPException(status_code=429, detail=f"Juda ko'p urinish. {e.seconds} soniyadan keyin urinib ko'ring")
    except RPCError as e:
        logger.error(f"RPC error in send_code: {str(e)}")
        raise HTTPException(status_code=400, detail=f"Telegram API xatosi: {str(e)}")
    except Exception as e:
        logger.error(f"Unexpected error in send_code: {str(e)}")
        raise HTTPException(status_code=500, detail=f"Kod yuborishda xatolik: {str(e)}")


# 2. Confirm code
@router.post("/confirm_code")
async def confirm_code(data: ConfirmCodeSchema, db: AsyncSession = Depends(get_db)):
    """Tasdiqlash kodini tekshirish"""
    try:
        phone_number = data.phone_number.strip()
        if not phone_number.startswith('+'):
            phone_number = '+' + phone_number
            
        user = await get_user_by_phone(db, phone_number)
        if not user:
            raise HTTPException(status_code=404, detail="Foydalanuvchi topilmadi. Avval kod so'rang")

        if not user.session_string:
            raise HTTPException(status_code=400, detail="Session mavjud emas. Avval kod so'rang")

        client = create_client(user.session_string)
        await safe_client_operation(client, "confirm_code")

        try:
            # phone_code_hash ni tekshirish
            if not user.phone_code_hash:
                logger.error(f"Missing phone_code_hash for {phone_number}")
                # phone_code_hash yo'q bo'lsa, yangi kod so'rashni taklif qilamiz
                await client.disconnect()
                raise HTTPException(
                    status_code=400, 
                    detail="Phone code hash topilmadi. Iltimos, yangi kod so'rang"
                )
            
            # Kodni tekshirish
            logger.info(f"Attempting to sign in {phone_number} with code {data.code[:2]}***")
            signed_in_user = await client.sign_in(
                phone=phone_number, 
                code=data.code.strip(),
                phone_code_hash=user.phone_code_hash
            )
            
            # Muvaffaqiyatli login - sessionni saqlash
            user.session_string = StringSession.save(client.session)
            user.is_authenticated = True
            user.phone_code_hash = None  # Tozalash
            db.add(user)
            await db.commit()
            
            await client.disconnect()
            
            logger.info(f"User {phone_number} successfully signed in")
            return {
                "status": True, 
                "message": "Muvaffaqiyatli tizimga kirdingiz",
                "user_id": signed_in_user.id if signed_in_user else None
            }
            
        except SessionPasswordNeededError:
            # 2FA kerak
            logger.info(f"2FA required for {phone_number}")
            user.session_string = StringSession.save(client.session)
            db.add(user)
            await db.commit()
            await client.disconnect()
            
            return {
                "status": False, 
                "two_auth": True, 
                "message": "Ikki bosqichli autentifikatsiya paroli kerak"
            }
            
    except PhoneCodeInvalidError:
        logger.error(f"Invalid code for {phone_number}: {data.code}")
        raise HTTPException(status_code=400, detail="Tasdiqlash kodi noto'g'ri")
    except RPCError as e:
        logger.error(f"RPC error in confirm_code: {str(e)}")
        if "PHONE_CODE_EXPIRED" in str(e):
            raise HTTPException(status_code=400, detail="Kod muddati tugagan. Yangi kod so'rang")
        elif "PHONE_CODE_EMPTY" in str(e):
            raise HTTPException(status_code=400, detail="Kod bo'sh. Iltimos, kodni kiriting")
        else:
            raise HTTPException(status_code=400, detail=f"Telegram API xatosi: {str(e)}")
    except Exception as e:
        logger.error(f"Unexpected error in confirm_code: {str(e)}")
        raise HTTPException(status_code=500, detail=f"Kodni tekshirishda xatolik: {str(e)}")


# 3. Two-Factor Auth (password)
@router.post("/password")
async def confirm_password(data: PasswordSchema, db: AsyncSession = Depends(get_db)):
    """Ikki bosqichli autentifikatsiya parolini tekshirish"""
    try:
        phone_number = data.phone_number.strip()
        if not phone_number.startswith('+'):
            phone_number = '+' + phone_number
            
        user = await get_user_by_phone(db, phone_number)
        if not user or not user.session_string:
            raise HTTPException(status_code=404, detail="Foydalanuvchi sessiyasi topilmadi")

        client = create_client(user.session_string)
        await safe_client_operation(client, "confirm_password")

        try:
            # Parol bilan tizimga kirish
            signed_in_user = await client.sign_in(password=data.password.strip())
            
            # Sessionni yangilash
            user.session_string = StringSession.save(client.session)
            user.is_authenticated = True
            db.add(user)
            await db.commit()
            
            await client.disconnect()
            
            logger.info(f"User {phone_number} authenticated with 2FA")
            return {
                "status": True, 
                "message": "Ikki bosqichli autentifikatsiya muvaffaqiyatli",
                "user_id": signed_in_user.id if signed_in_user else None
            }
            
        except PasswordHashInvalidError:
            logger.error(f"Invalid 2FA password for {phone_number}")
            raise HTTPException(status_code=400, detail="Parol noto'g'ri")
            
    except Exception as e:
        logger.error(f"Unexpected error in confirm_password: {str(e)}")
        raise HTTPException(status_code=500, detail="Parolni tekshirishda xatolik yuz berdi")


# 4. Send message
@router.post("/send_message")
async def send_message(data: SendMessageSchema, db: AsyncSession = Depends(get_db)):
    """Telegram orqali xabar yoki media yuborish"""
    phone_number = data.phone_number.strip()
    if not phone_number.startswith('+'):
        phone_number = '+' + phone_number

    # Foydalanuvchini olish
    result = await db.execute(select(Users).where(Users.phone_number == phone_number))
    user = result.scalars().first()
    if not user or not user.session_string:
        raise HTTPException(status_code=404, detail="Avval tizimga kiring (session topilmadi)")

    client = create_client(user.session_string)
    await client.connect()

    try:
        if data.media_url and data.media_url.strip():
            # 🖼 Media + caption yuborish
            sent_message = await client.send_file(
                entity=data.client_number.strip(),
                file=data.media_url.strip(),
                caption=data.message.strip() if data.message else None
            )
        else:
            # ✉️ Oddiy text yuborish
            if not data.message or not data.message.strip():
                raise HTTPException(status_code=400, detail="Xabar matni bo‘sh bo‘lishi mumkin emas")

            sent_message = await client.send_message(
                entity=data.client_number.strip(),
                message=data.message.strip()
            )

        return {
            "status": True,
            "message": "Xabar muvaffaqiyatli yuborildi",
            "message_id": sent_message.id if sent_message else None
        }

    except ValueError:
        raise HTTPException(status_code=400, detail="Noto‘g‘ri qabul qiluvchi raqam yoki username")
    except Exception as e:
        raise HTTPException(status_code=400, detail=f"Xabar yuborishda xatolik: {str(e)}")
    finally:
        await client.disconnect()

# 5. Get client info
@router.post("/get_client_info")
async def get_client_info(data: ClientInfoSchema, db: AsyncSession = Depends(get_db)):
    """Telegram foydalanuvchisi haqida ma'lumot olish (universal usul)"""
    try:
        phone_number = data.phone_number.strip()
        if not phone_number.startswith('+'):
            phone_number = '+' + phone_number
        contact_name = data.contact_name
        # Foydalanuvchi sessiyasini olish
        result = await db.execute(
            select(Users).where(Users.phone_number == phone_number)
        )
        user = result.scalars().first()
        if not user or not user.session_string:
            raise HTTPException(status_code=404, detail="Avval tizimga kiring (session topilmadi)")

        client = create_client(user.session_string)
        await safe_client_operation(client, "get_client_info")

        try:
            target = data.client_number.strip()
            entity = None
            found_method = None

            # 1. Usul: Agar username bo'lsa (@ bilan)
            if target.startswith('@') or (not target.startswith('+') and not target.isdigit()):
                try:
                    entity = await client.get_entity(target)
                    found_method = "username"
                    logger.info(f"Found via username: {target}")
                except Exception as e:
                    logger.warning(f"Username search failed: {str(e)}")

            # 2. Usul: Agar ID bo'lsa (faqat raqamlar)
            elif target.isdigit():
                try:
                    entity = await client.get_entity(int(target))
                    found_method = "user_id"
                    logger.info(f"Found via user ID: {target}")
                except Exception as e:
                    logger.warning(f"User ID search failed: {str(e)}")

            # 3. Usul: Agar telefon raqam bo'lsa - kontakt import
            elif target.startswith("+"):
                try:
                    from telethon.tl.types import InputPhoneContact
                    from telethon.tl.functions.contacts import ImportContactsRequest
                    
                    contact = InputPhoneContact(
                        client_id=0,
                        phone=target,
                        first_name=contact_name,
                        last_name=""
                    )
                    import_result = await client(ImportContactsRequest([contact]))
                    if import_result.users:
                        entity = import_result.users[0]
                        found_method = "phone_contact"
                        logger.info(f"Found via phone contact import: {target}")
                    else:
                        logger.warning(f"Phone contact not found in contacts: {target}")
                except Exception as e:
                    logger.warning(f"Phone contact import failed: {str(e)}")

            # 4. Usul: Global search (ResolveUsernameRequest)
            if not entity and not target.startswith('+'):
                try:
                    from telethon.tl.functions.contacts import ResolveUsernameRequest
                    clean_username = target.replace('@', '') if target.startswith('@') else target
                    resolve_result = await client(ResolveUsernameRequest(clean_username))
                    if resolve_result.users:
                        entity = resolve_result.users[0]
                        found_method = "resolve_username"
                        logger.info(f"Found via resolve username: {clean_username}")
                except Exception as e:
                    logger.warning(f"Resolve username failed: {str(e)}")

            # 5. Usul: Search messages (agar chat mavjud bo'lsa)
            if not entity:
                try:
                    from telethon.tl.functions.messages import SearchRequest
                    from telethon.tl.types import InputMessagesFilterEmpty
                    
                    # Bu usul faqat agar avval chat qilgan bo'lsangiz ishlaydi
                    search_result = await client(SearchRequest(
                        peer=target,
                        q='',
                        filter=InputMessagesFilterEmpty(),
                        min_date=None,
                        max_date=None,
                        offset_id=0,
                        add_offset=0,
                        limit=1,
                        max_id=0,
                        min_id=0,
                        hash=0
                    ))
                    if hasattr(search_result, 'users') and search_result.users:
                        entity = search_result.users[0]
                        found_method = "message_search"
                        logger.info(f"Found via message search: {target}")
                except Exception as e:
                    logger.warning(f"Message search failed: {str(e)}")

            # Agar hech narsa topilmasa
            if not entity:
                await client.disconnect()
                error_msg = f"Foydalanuvchi topilmadi: {target}"
                if target.startswith('+'):
                    error_msg += " (Telefon raqam bo'yicha faqat kontaktlardagi foydalanuvchilarni topish mumkin)"
                elif target.isdigit():
                    error_msg += " (User ID topilmadi)"
                else:
                    error_msg += " (Username topilmadi yoki mavjud emas)"
                
                raise HTTPException(status_code=404, detail=error_msg)

            # To'liq ma'lumotlarni olish
            full_info = None
            try:
                from telethon.tl.functions.users import GetFullUserRequest
                full_info = await client(GetFullUserRequest(entity.id))
                logger.info(f"Got full user info for {entity.id}")
            except Exception as e:
                logger.warning(f"GetFullUserRequest failed: {str(e)}")

            # Ma'lumotlarni to'plash
            user_data = entity
            bio = None
            common_chats = 0
            
            if full_info:
                if hasattr(full_info, 'full_user'):
                    bio = getattr(full_info.full_user, 'about', None)
                    common_chats = getattr(full_info.full_user, 'common_chats_count', 0)
                elif hasattr(full_info, 'about'):
                    bio = full_info.about

            # Result
            result_data = {
                "id": user_data.id,
                "username": getattr(user_data, "username", None),
                "phone": getattr(user_data, "phone", None),
                "first_name": getattr(user_data, "first_name", None),
                "last_name": getattr(user_data, "last_name", None),
                "is_bot": getattr(user_data, "bot", False),
                "is_verified": getattr(user_data, "verified", False),
                "is_premium": getattr(user_data, "premium", False),
                "bio": bio,
                "common_chats": common_chats,
                "found_via": found_method,  # Qaysi usul bilan topilganligi
                "access_hash": getattr(user_data, "access_hash", None)
            }

            await client.disconnect()
            
            logger.info(f"Client info retrieved successfully for {target} via {found_method}")
            return result_data

        except HTTPException:
            raise  # HTTP exceptionlarni qayta ko'tarish
        except Exception as e:
            logger.error(f"Error getting client info: {str(e)}")
            raise HTTPException(status_code=400, detail=f"Ma'lumot olishda xatolik: {str(e)}")

    except Exception as e:
        logger.error(f"Unexpected error in get_client_info: {str(e)}")
        raise HTTPException(status_code=500, detail="Ma'lumot olishda kutilmagan xatolik")

# 6. Logout user
@router.post("/logout")
async def logout_user(phone_number: str, db: AsyncSession = Depends(get_db)):
    """Foydalanuvchini tizimdan chiqarish"""
    try:
        phone_number = phone_number.strip()
        if not phone_number.startswith('+'):
            phone_number = '+' + phone_number
            
        user = await get_user_by_phone(db, phone_number)
        if not user:
            raise HTTPException(status_code=404, detail="Foydalanuvchi topilmadi")

        if user.session_string:
            try:
                client = create_client(user.session_string)
                await client.connect()
                await client.log_out()
                await client.disconnect()
            except Exception as e:
                logger.warning(f"Error during logout for {phone_number}: {str(e)}")

        # Ma'lumotlarni tozalash
        user.session_string = None
        user.is_authenticated = False
        user.phone_code_hash = None
        db.add(user)
        await db.commit()
        
        logger.info(f"User {phone_number} logged out successfully")
        return {"status": True, "message": "Tizimdan muvaffaqiyatli chiqildi"}
        
    except Exception as e:
        logger.error(f"Unexpected error in logout: {str(e)}")
        raise HTTPException(status_code=500, detail="Tizimdan chiqishda xatolik")


# 7. Check session status
@router.get("/session_status/{phone_number}")
async def check_session_status(phone_number: str, db: AsyncSession = Depends(get_db)):
    """Session holatini tekshirish"""
    try:
        phone_number = phone_number.strip()
        if not phone_number.startswith('+'):
            phone_number = '+' + phone_number
            
        user = await get_user_by_phone(db, phone_number)
        if not user:
            return {"status": False, "authenticated": False, "message": "Foydalanuvchi topilmadi"}

        if not user.session_string:
            return {"status": False, "authenticated": False, "message": "Session mavjud emas"}

        try:
            client = create_client(user.session_string)
            await client.connect()
            
            # Session yaroqliligini tekshirish
            me = await client.get_me()
            await client.disconnect()
            
            if me:
                return {
                    "status": True, 
                    "authenticated": True, 
                    "message": "Session faol",
                    "user_id": me.id,
                    "username": me.username
                }
            else:
                return {"status": False, "authenticated": False, "message": "Session yaroqsiz"}
                
        except AuthKeyUnregisteredError:
            # Session yaroqsiz - tozalash
            user.session_string = None
            user.is_authenticated = False
            db.add(user)
            await db.commit()
            return {"status": False, "authenticated": False, "message": "Session yaroqsiz"}
            
    except Exception as e:
        logger.error(f"Error checking session status: {str(e)}")
        return {"status": False, "authenticated": False, "message": "Session tekshirishda xatolik"}