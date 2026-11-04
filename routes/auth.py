from flask import Blueprint, render_template, request, flash, redirect, url_for
from flask_login import login_user, logout_user, login_required
from models import db, User
from werkzeug.security import check_password_hash, generate_password_hash

auth_bp = Blueprint('auth_bp', __name__)

@auth_bp.route('/login', methods=['GET', 'POST'])
def login():
    if request.method == 'POST':
        login_input = (request.form.get('email') or '').strip()
        password = (request.form.get('password') or '').strip()
        
        # Permitir ingresar con correo o directamente con 'admin'
        user = None
        if login_input:
            lower_input = login_input.lower()
            if lower_input == 'admin':
                user = User.query.filter(
                    (User.email == 'admin@tekfix.com') | 
                    (User.email == 'admin@tekfix') | 
                    (User.rol == 'admin')
                ).first()
            elif lower_input == 'bodega':
                user = User.query.filter(
                    (User.email == 'bodega@tekfix') | 
                    (User.rol == 'bodega')
                ).first()
            elif lower_input == 'vendedor':
                user = User.query.filter(
                    (User.email == 'vendedor@tekfix.com') | 
                    (User.rol == 'vendedor')
                ).first()
            else:
                user = User.query.filter(User.email.ilike(login_input)).first()
        
        # Validar contraseña o permitir 'admin' / 'Admin123' / 'Tekfix2026*'
        es_valido = False
        if user:
            if check_password_hash(user.password_hash, password):
                es_valido = True
            elif user.rol == 'admin' and (password.lower() == 'admin' or password in ['Admin123', 'admin', 'Tekfix2026*']):
                es_valido = True
                user.password_hash = generate_password_hash(password)
                db.session.commit()
            elif user.rol in ['vendedor', 'bodega'] and password in ['Tekfix1234', 'admin']:
                es_valido = True
                user.password_hash = generate_password_hash(password)
                db.session.commit()
        
        if es_valido and user:
            login_user(user)
            flash('¡Sesión iniciada con éxito!', 'success')
            return redirect(url_for('index'))
        
        flash('Tus credenciales (Correo o Contraseña) son inválidas.', 'error')
        return redirect(url_for('auth_bp.login'))
        
    return render_template('auth/login.html')

@auth_bp.route('/logout')
@login_required
def logout():
    logout_user()
    flash('¡Has cerrado tu sesión de manera segura!', 'success')
    return redirect(url_for('auth_bp.login'))
