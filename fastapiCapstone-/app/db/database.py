from collections.abc import Iterator

from sqlalchemy import create_engine
from sqlalchemy.orm import DeclarativeBase, Session, sessionmaker


class Base(DeclarativeBase):
	pass


engine = create_engine(
	"sqlite:///./netpulse.db", connect_args={"check_same_thread": False}
)
SessionLocal = sessionmaker(bind=engine)


def get_session() -> Iterator[Session]:
	session = SessionLocal()
	try:
		yield session
		session.commit()
	except BaseException:
		session.rollback()
		raise
	finally:
		session.close()