"""Add 18 Nigerian bookmakers

Revision ID: 002
Revises: 001
Create Date: 2024-01-02
"""
from alembic import op

revision = "002"
down_revision = "001"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute("""
        INSERT INTO bookmaker (slug, display_name, base_url, scraper_engine, country_code)
        VALUES
          ('bet9ja',         'Bet9ja',           'https://web.bet9ja.com',                    'playwright',  'NG'),
          ('sportybet',      'SportyBet',         'https://www.sportybet.com/ng',              'curl_cffi',   'NG'),
          ('betking',        'BetKing',           'https://www.betking.com',                   'curl_cffi',   'NG'),
          ('accessbet',      'AccessBet',         'https://www.accessbet.com',                 'curl_cffi',   'NG'),
          ('1xbet',          '1xBet',             'https://1xbet.ng',                          'playwright',  'NG'),
          ('merrybet',       'MerryBet',          'https://www.merrybet.com',                  'curl_cffi',   'NG'),
          ('betpawa',        'BetPawa',           'https://www.betpawa.ng',                    'curl_cffi',   'NG'),
          ('bangbet',        'BangBet',           'https://bangbet.com/ng',                    'curl_cffi',   'NG'),
          ('betway',         'Betway',            'https://www.betway.com.ng',                 'curl_cffi',   'NG'),
          ('nairabet',       'NairaBet',          'https://www.nairabet.com',                  'curl_cffi',   'NG'),
          ('22bet',          '22Bet',             'https://22bet.ng',                          'curl_cffi',   'NG'),
          ('melbet',         'Melbet',            'https://melbet.ng',                         'curl_cffi',   'NG'),
          ('surebet247',     'SureBet247',        'https://www.surebet247.com',                'curl_cffi',   'NG'),
          ('betbonanza',     'BetBonanza',        'https://www.betbonanza.com',                'curl_cffi',   'NG'),
          ('paripesa',       'Paripesa',          'https://paripesa.bet',                      'playwright',  'NG'),
          ('mozzartbet',     'Mozzartbet',        'https://www.mozzartbet.com.ng',             'curl_cffi',   'NG'),
          ('livescorebet',   'LiveScore Bet',     'https://www.livescorebet.com',              'curl_cffi',   'NG'),
          ('hollywoodbets',  'Hollywoodbets',     'https://www.hollywoodbets.net',             'curl_cffi',   'NG')
        ON CONFLICT (slug) DO UPDATE SET
          display_name   = EXCLUDED.display_name,
          base_url       = EXCLUDED.base_url,
          scraper_engine = EXCLUDED.scraper_engine
    """)


def downgrade() -> None:
    slugs = (
        'bet9ja','sportybet','betking','accessbet','1xbet','merrybet',
        'betpawa','bangbet','betway','nairabet','22bet','melbet',
        'surebet247','betbonanza','paripesa','mozzartbet','livescorebet','hollywoodbets'
    )
    op.execute(f"DELETE FROM bookmaker WHERE slug IN {slugs}")
